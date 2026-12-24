#include <Python.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <utility>
#include <vector>

namespace {

constexpr double kInf = std::numeric_limits<double>::infinity();

long long py_round_to_ll(double value) {
    const double low = std::floor(value);
    const double frac = value - low;
    if (frac < 0.5) return static_cast<long long>(low);
    if (frac > 0.5) return static_cast<long long>(low) + 1;
    const long long integer = static_cast<long long>(low);
    return (integer % 2 == 0) ? integer : integer + 1;
}

struct Candidate {
    int start_ms = 0;
    int end_ms = 0;
    double quality = 0.0;
    int duration_ms = 0;
    double voiced_offset = 0.0;
};

struct SpeechInterval {
    int start_ms = 0;
    int end_ms = 0;
};

bool parse_sequence(PyObject* obj, const char* name) {
    if (!PySequence_Check(obj) || PyUnicode_Check(obj) || PyBytes_Check(obj)) {
        PyErr_Format(PyExc_TypeError, "%s must be a sequence", name);
        return false;
    }
    return true;
}

bool parse_pair_ints(PyObject* item, int& first, int& second) {
    PyObject* seq = PySequence_Fast(item, "expected a 2-item sequence");
    if (!seq) return false;
    if (PySequence_Fast_GET_SIZE(seq) != 2) {
        Py_DECREF(seq);
        PyErr_SetString(PyExc_ValueError, "expected a 2-item sequence");
        return false;
    }
    const long long a = PyLong_AsLongLong(PySequence_Fast_GET_ITEM(seq, 0));
    const long long b = PyLong_AsLongLong(PySequence_Fast_GET_ITEM(seq, 1));
    Py_DECREF(seq);
    if (PyErr_Occurred()) return false;
    first = static_cast<int>(a);
    second = static_cast<int>(b);
    return true;
}

bool parse_candidate_tuple(PyObject* item, Candidate& cand) {
    PyObject* seq = PySequence_Fast(item, "candidate must be a sequence");
    if (!seq) return false;
    if (PySequence_Fast_GET_SIZE(seq) != 5) {
        Py_DECREF(seq);
        PyErr_SetString(PyExc_ValueError, "candidate must have 5 fields");
        return false;
    }
    const long long start = PyLong_AsLongLong(PySequence_Fast_GET_ITEM(seq, 0));
    const long long end = PyLong_AsLongLong(PySequence_Fast_GET_ITEM(seq, 1));
    const double quality = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(seq, 2));
    const long long duration = PyLong_AsLongLong(PySequence_Fast_GET_ITEM(seq, 3));
    const double voiced = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(seq, 4));
    Py_DECREF(seq);
    if (PyErr_Occurred()) return false;
    cand.start_ms = static_cast<int>(start);
    cand.end_ms = static_cast<int>(end);
    cand.quality = quality;
    cand.duration_ms = static_cast<int>(duration);
    cand.voiced_offset = voiced;
    return true;
}

double voiced_before(const std::vector<SpeechInterval>& speech, int t_ms) {
    double total = 0.0;
    for (const auto& span : speech) {
        if (t_ms <= span.start_ms) break;
        const int upper = std::min(t_ms, span.end_ms);
        total += static_cast<double>(upper - span.start_ms);
        if (t_ms < span.end_ms) break;
    }
    return std::max(0.0, total);
}

std::vector<double> build_speech_prefix(const std::vector<SpeechInterval>& speech) {
    std::vector<double> prefix(speech.size() + 1, 0.0);
    for (size_t i = 0; i < speech.size(); ++i) {
        prefix[i + 1] = prefix[i] + static_cast<double>(speech[i].end_ms - speech[i].start_ms);
    }
    return prefix;
}

// 与 voiced_before 等价：先用二分找到第一个结束时间晚于 t 的语音段，前缀和直接给出此前全部时长。
double voiced_before_fast(const std::vector<SpeechInterval>& speech, const std::vector<double>& prefix, int t_ms) {
    size_t lo = 0;
    size_t hi = speech.size();
    while (lo < hi) {
        const size_t mid = lo + (hi - lo) / 2;
        if (speech[mid].end_ms <= t_ms) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    double total = prefix[lo];
    if (lo < speech.size() && speech[lo].start_ms < t_ms) {
        total += static_cast<double>(t_ms - speech[lo].start_ms);
    }
    return std::max(0.0, total);
}

// 与 time_bounds_at_voiced_offset 等价，用前缀和 + 二分代替每次线性扫描语音段。
std::pair<int, int> time_bounds_fast(
    const std::vector<SpeechInterval>& speech,
    const std::vector<double>& prefix,
    double offset_ms
) {
    const double total = prefix.back();
    if (offset_ms <= 1e-6) return {speech.front().start_ms, speech.front().start_ms};
    if (offset_ms >= total - 1e-6) return {speech.back().end_ms, speech.back().end_ms};
    auto it = std::lower_bound(prefix.begin() + 1, prefix.end(), offset_ms - 1e-6);
    size_t m = static_cast<size_t>(it - prefix.begin());
    if (m < 1) m = 1;
    if (m > speech.size()) m = speech.size();
    const size_t i = m - 1;
    if (std::fabs(offset_ms - prefix[m]) <= 1e-6) {
        if (m < speech.size()) return {speech[i].end_ms, speech[m].start_ms};
        return {speech[i].end_ms, speech[i].end_ms};
    }
    const int t = static_cast<int>(py_round_to_ll(speech[i].start_ms + (offset_ms - prefix[i])));
    return {t, t};
}

PyObject* build_candidates(PyObject* /*self*/, PyObject* args) {
    PyObject* hard_obj = nullptr;
    PyObject* soft_obj = nullptr;
    PyObject* speech_obj = nullptr;
    int speech_start = 0;
    int speech_end = 0;
    if (!PyArg_ParseTuple(args, "OOOii", &hard_obj, &soft_obj, &speech_obj, &speech_start, &speech_end)) return nullptr;
    if (!parse_sequence(hard_obj, "hard_pauses") || !parse_sequence(soft_obj, "soft_gaps") || !parse_sequence(speech_obj, "speech")) {
        return nullptr;
    }

    std::vector<std::pair<int, int>> hard;
    PyObject* hard_seq = PySequence_Fast(hard_obj, "hard_pauses must be a sequence");
    if (!hard_seq) return nullptr;
    const Py_ssize_t hard_n = PySequence_Fast_GET_SIZE(hard_seq);
    hard.reserve(static_cast<size_t>(hard_n));
    for (Py_ssize_t i = 0; i < hard_n; ++i) {
        int s = 0, e = 0;
        if (!parse_pair_ints(PySequence_Fast_GET_ITEM(hard_seq, i), s, e)) {
            Py_DECREF(hard_seq);
            return nullptr;
        }
        hard.emplace_back(s, e);
    }
    Py_DECREF(hard_seq);

    struct SoftGap {
        int start_ms = 0;
        int end_ms = 0;
        double depth_db = 0.0;
        int duration_ms = 0;
    };
    std::vector<SoftGap> soft;
    PyObject* soft_seq = PySequence_Fast(soft_obj, "soft_gaps must be a sequence");
    if (!soft_seq) return nullptr;
    const Py_ssize_t soft_n = PySequence_Fast_GET_SIZE(soft_seq);
    soft.reserve(static_cast<size_t>(soft_n));
    for (Py_ssize_t i = 0; i < soft_n; ++i) {
        PyObject* item = PySequence_Fast(PySequence_Fast_GET_ITEM(soft_seq, i), "soft gap must be a sequence");
        if (!item) {
            Py_DECREF(soft_seq);
            return nullptr;
        }
        if (PySequence_Fast_GET_SIZE(item) != 4) {
            Py_DECREF(item);
            Py_DECREF(soft_seq);
            PyErr_SetString(PyExc_ValueError, "soft gap must have 4 fields");
            return nullptr;
        }
        const long long s = PyLong_AsLongLong(PySequence_Fast_GET_ITEM(item, 0));
        const long long e = PyLong_AsLongLong(PySequence_Fast_GET_ITEM(item, 1));
        const double depth = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(item, 2));
        const long long dur = PyLong_AsLongLong(PySequence_Fast_GET_ITEM(item, 3));
        Py_DECREF(item);
        if (PyErr_Occurred()) {
            Py_DECREF(soft_seq);
            return nullptr;
        }
        soft.push_back({static_cast<int>(s), static_cast<int>(e), depth, static_cast<int>(dur)});
    }
    Py_DECREF(soft_seq);

    std::vector<SpeechInterval> speech;
    PyObject* speech_seq = PySequence_Fast(speech_obj, "speech must be a sequence");
    if (!speech_seq) return nullptr;
    const Py_ssize_t speech_n = PySequence_Fast_GET_SIZE(speech_seq);
    speech.reserve(static_cast<size_t>(speech_n));
    for (Py_ssize_t i = 0; i < speech_n; ++i) {
        int s = 0, e = 0;
        if (!parse_pair_ints(PySequence_Fast_GET_ITEM(speech_seq, i), s, e)) {
            Py_DECREF(speech_seq);
            return nullptr;
        }
        speech.push_back({s, e});
    }
    Py_DECREF(speech_seq);

    std::vector<Candidate> cands;
    cands.reserve(hard.size() + soft.size());
    for (const auto& p : hard) {
        cands.push_back({p.first, p.second, 1.0, p.second - p.first, 0.0});
    }
    for (const auto& gap : soft) {
        bool overlaps_hard = false;
        for (const auto& p : hard) {
            if (!(gap.end_ms <= p.first - 20 || gap.start_ms >= p.second + 20)) {
                overlaps_hard = true;
                break;
            }
        }
        if (overlaps_hard) continue;
        const double quality =
            0.10 + 0.75 * std::min(1.0, std::max(0.0, gap.depth_db - 8.0) / 75.0)
            + 0.15 * std::min(1.0, static_cast<double>(gap.duration_ms) / 240.0);
        cands.push_back({gap.start_ms, gap.end_ms, std::min(0.97, quality), gap.duration_ms, 0.0});
    }

    std::vector<Candidate> interior;
    interior.reserve(cands.size());
    for (const auto& c : cands) {
        if (c.start_ms > speech_start + 60 && c.end_ms < speech_end - 60) interior.push_back(c);
    }
    std::stable_sort(interior.begin(), interior.end(), [](const Candidate& a, const Candidate& b) {
        if (a.start_ms != b.start_ms) return a.start_ms < b.start_ms;
        return a.quality > b.quality;
    });
    std::vector<Candidate> deduped;
    deduped.reserve(interior.size());
    for (const auto& c : interior) {
        if (!deduped.empty() && c.start_ms < deduped.back().end_ms) {
            if (c.quality > deduped.back().quality) deduped.back() = c;
        } else {
            deduped.push_back(c);
        }
    }
    const std::vector<double> speech_prefix = build_speech_prefix(speech);
    for (auto& c : deduped) c.voiced_offset = voiced_before_fast(speech, speech_prefix, c.start_ms);

    PyObject* result = PyList_New(static_cast<Py_ssize_t>(deduped.size()));
    if (!result) return nullptr;
    for (size_t i = 0; i < deduped.size(); ++i) {
        const auto& c = deduped[i];
        PyObject* item = Py_BuildValue("(iidid)", c.start_ms, c.end_ms, c.quality, c.duration_ms, c.voiced_offset);
        if (!item) {
            Py_DECREF(result);
            return nullptr;
        }
        PyList_SET_ITEM(result, static_cast<Py_ssize_t>(i), item);
    }
    return result;
}

PyObject* match_pauses(PyObject* /*self*/, PyObject* args) {
    PyObject* cum_obj = nullptr;
    PyObject* strengths_obj = nullptr;
    PyObject* candidates_obj = nullptr;
    PyObject* priors_obj = Py_None;
    double rate = 0.0;
    double sigma = 0.0;
    double rate_cost_cap = 0.0;
    double min_block_ms = 0.0;
    if (!PyArg_ParseTuple(args, "OOOdddd|O", &cum_obj, &strengths_obj, &candidates_obj,
                          &rate, &sigma, &rate_cost_cap, &min_block_ms, &priors_obj)) {
        return nullptr;
    }
    if (!parse_sequence(cum_obj, "cum") || !parse_sequence(strengths_obj, "strengths") || !parse_sequence(candidates_obj, "candidates")) {
        return nullptr;
    }

    PyObject* cum_seq = PySequence_Fast(cum_obj, "cum must be a sequence");
    if (!cum_seq) return nullptr;
    const Py_ssize_t cum_len = PySequence_Fast_GET_SIZE(cum_seq);
    if (cum_len < 2) {
        Py_DECREF(cum_seq);
        PyErr_SetString(PyExc_ValueError, "cum must have at least 2 entries");
        return nullptr;
    }
    std::vector<double> cum(static_cast<size_t>(cum_len));
    for (Py_ssize_t i = 0; i < cum_len; ++i) {
        cum[static_cast<size_t>(i)] = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(cum_seq, i));
    }
    Py_DECREF(cum_seq);
    if (PyErr_Occurred()) return nullptr;
    const int n = static_cast<int>(cum_len) - 1;

    PyObject* strengths_seq = PySequence_Fast(strengths_obj, "strengths must be a sequence");
    if (!strengths_seq) return nullptr;
    if (PySequence_Fast_GET_SIZE(strengths_seq) < n - 1) {
        Py_DECREF(strengths_seq);
        PyErr_SetString(PyExc_ValueError, "strengths length mismatch");
        return nullptr;
    }
    std::vector<int> strengths(static_cast<size_t>(std::max(0, n - 1)));
    for (int i = 0; i < n - 1; ++i) {
        strengths[static_cast<size_t>(i)] = static_cast<int>(PyLong_AsLongLong(PySequence_Fast_GET_ITEM(strengths_seq, i)));
    }
    Py_DECREF(strengths_seq);
    if (PyErr_Occurred()) return nullptr;

    PyObject* cand_seq = PySequence_Fast(candidates_obj, "candidates must be a sequence");
    if (!cand_seq) return nullptr;
    const Py_ssize_t cand_len = PySequence_Fast_GET_SIZE(cand_seq);
    std::vector<Candidate> candidates(static_cast<size_t>(cand_len));
    for (Py_ssize_t i = 0; i < cand_len; ++i) {
        if (!parse_candidate_tuple(PySequence_Fast_GET_ITEM(cand_seq, i), candidates[static_cast<size_t>(i)])) {
            Py_DECREF(cand_seq);
            return nullptr;
        }
    }
    Py_DECREF(cand_seq);

    std::vector<double> priors(static_cast<size_t>(std::max(0, n - 1)), 0.0);
    bool has_priors = false;
    if (priors_obj != Py_None) {
        PyObject* prior_seq = PySequence_Fast(priors_obj, "priors must be a sequence or None");
        if (!prior_seq) return nullptr;
        const Py_ssize_t plen = PySequence_Fast_GET_SIZE(prior_seq);
        if (plen >= n - 1) {
            has_priors = true;
            for (int i = 0; i < n - 1; ++i) {
                priors[static_cast<size_t>(i)] = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(prior_seq, i));
            }
        }
        Py_DECREF(prior_seq);
        if (PyErr_Occurred()) return nullptr;
    }

    const int m = static_cast<int>(candidates.size());
    auto no_match_result = [&]() -> PyObject* {
        PyObject* out = PyList_New(n + 1);
        if (!out) return nullptr;
        for (int k = 0; k <= n; ++k) PyList_SET_ITEM(out, k, PyLong_FromLong(-1));
        return out;
    };
    if (n < 2 || m == 0) return no_match_result();

    const double total_w = cum[static_cast<size_t>(n)];
    const double total_voiced = rate * total_w;
    const double sigma2_unit = (sigma * rate) * (sigma * rate);

    auto segment_cost = [&](double dv, double dw) -> double {
        const double expected = rate * dw;
        const double deviation = dv - expected;
        const double sigma2 = sigma2_unit * std::max(0.5, dw);
        return std::min(deviation * deviation / (2.0 * sigma2), rate_cost_cap);
    };
    auto reward = [&](int k, const Candidate& c) -> double {
        const int s = strengths[static_cast<size_t>(k - 1)];
        const double duration_bonus = std::min(1.0, static_cast<double>(c.duration_ms) / 300.0);
        double base;
        if (s == 2) base = 10.0 * c.quality + 1.2 * duration_bonus;
        else if (s == 1) base = 4.2 * c.quality + 0.4 * duration_bonus;
        else base = 0.9 * c.quality;
        const double prior = has_priors ? priors[static_cast<size_t>(k - 1)] : 0.0;
        if (prior > 0.0) {
            const double scale = std::max(80.0, 0.45 * prior);
            const double diff = (static_cast<double>(c.duration_ms) - prior) / scale;
            const double d2 = diff * diff;
            base -= 2.5 * d2 / (1.0 + d2);
        }
        return base;
    };

    const size_t total_states = static_cast<size_t>(n) * static_cast<size_t>(m);
    std::vector<double> dp(total_states, kInf);
    std::vector<int> prev_k(total_states, -1);
    std::vector<int> prev_j(total_states, -1);
    const size_t stride = static_cast<size_t>(m);
    const double cap = rate_cost_cap;

    // 候选停顿的 voiced_offset 随时间单调递增，预计算残差 resid[k][j] = v_j - rate * cum[k]，
    // 使内层转移的偏差只剩一次减法，并把 (k, k0) 相关的常数全部提到 j 循环外。
    std::vector<double> voiced(stride);
    for (int j = 0; j < m; ++j) voiced[static_cast<size_t>(j)] = candidates[static_cast<size_t>(j)].voiced_offset;
    std::vector<double> resid(static_cast<size_t>(n + 1) * stride);
    for (int k = 0; k <= n; ++k) {
        const double base = rate * cum[static_cast<size_t>(k)];
        double* row = &resid[static_cast<size_t>(k) * stride];
        for (int j = 0; j < m; ++j) row[j] = voiced[static_cast<size_t>(j)] - base;
    }
    std::vector<double> reward_table(static_cast<size_t>(n) * stride, 0.0);
    for (int k = 1; k < n; ++k) {
        double* row = &reward_table[static_cast<size_t>(k) * stride];
        for (int j = 0; j < m; ++j) row[j] = reward(k, candidates[static_cast<size_t>(j)]);
    }
    std::vector<double> pre(stride);
    std::vector<int> bk_arr(stride);
    std::vector<int> bj_arr(stride);

    for (int k = 1; k < n; ++k) {
        const double w_k = cum[static_cast<size_t>(k)];
        const double* res_k = &resid[static_cast<size_t>(k) * stride];
        const double k_min = static_cast<double>(k) * min_block_ms;
        const double start_inv2s = 1.0 / (2.0 * sigma2_unit * std::max(0.5, w_k));
        for (int j = 0; j < m; ++j) {
            if (voiced[static_cast<size_t>(j)] >= k_min) {
                const double dev = res_k[j];
                double seg = dev * dev * start_inv2s;
                if (seg > cap) seg = cap;
                pre[static_cast<size_t>(j)] = seg;
                bk_arr[static_cast<size_t>(j)] = -2;
            } else {
                pre[static_cast<size_t>(j)] = kInf;
                bk_arr[static_cast<size_t>(j)] = -1;
            }
            bj_arr[static_cast<size_t>(j)] = -1;
        }
        for (int k0 = 1; k0 < k; ++k0) {
            const double dw = w_k - cum[static_cast<size_t>(k0)];
            if (dw <= 0.0) continue;
            const double inv2s = 1.0 / (2.0 * sigma2_unit * std::max(0.5, dw));
            const double min_dv = static_cast<double>(k - k0) * min_block_ms;
            const double* base_row = &dp[static_cast<size_t>(k0) * stride];
            const double* res_k0 = &resid[static_cast<size_t>(k0) * stride];
            int j0_max = -1;
            for (int j = 0; j < m; ++j) {
                const double vj = voiced[static_cast<size_t>(j)];
                while (j0_max + 1 < j && vj - voiced[static_cast<size_t>(j0_max + 1)] >= min_dv) ++j0_max;
                if (j0_max < 0) continue;
                const double rk = res_k[j];
                double best = pre[static_cast<size_t>(j)];
                int best_k0 = bk_arr[static_cast<size_t>(j)];
                int best_j0 = bj_arr[static_cast<size_t>(j)];
                for (int j0 = 0; j0 <= j0_max; ++j0) {
                    const double base = base_row[j0];
                    if (base == kInf) continue;
                    const double dev = rk - res_k0[j0];
                    double seg = dev * dev * inv2s;
                    if (seg > cap) seg = cap;
                    const double cost = base + seg;
                    if (cost < best) {
                        best = cost;
                        best_k0 = k0;
                        best_j0 = j0;
                    }
                }
                pre[static_cast<size_t>(j)] = best;
                bk_arr[static_cast<size_t>(j)] = best_k0;
                bj_arr[static_cast<size_t>(j)] = best_j0;
            }
        }
        double* dp_row = &dp[static_cast<size_t>(k) * stride];
        int* pk_row = &prev_k[static_cast<size_t>(k) * stride];
        int* pj_row = &prev_j[static_cast<size_t>(k) * stride];
        const double* rew_row = &reward_table[static_cast<size_t>(k) * stride];
        for (int j = 0; j < m; ++j) {
            const double value = pre[static_cast<size_t>(j)];
            dp_row[j] = value == kInf ? kInf : value - rew_row[j];
            pk_row[j] = bk_arr[static_cast<size_t>(j)];
            pj_row[j] = bj_arr[static_cast<size_t>(j)];
        }
    }

    double best_total = kInf;
    int best_k = -1;
    int best_j = -1;
    if (total_voiced >= static_cast<double>(n) * min_block_ms) {
        best_total = segment_cost(total_voiced, total_w);
        best_k = -2;
        best_j = -1;
    }
    const double total_res = total_voiced - rate * total_w;
    for (int k0 = 1; k0 < n; ++k0) {
        const double dw = total_w - cum[static_cast<size_t>(k0)];
        if (dw <= 0.0) continue;
        const double inv2s = 1.0 / (2.0 * sigma2_unit * std::max(0.5, dw));
        const double min_dv = static_cast<double>(n - k0) * min_block_ms;
        const double* base_row = &dp[static_cast<size_t>(k0) * stride];
        const double* res_k0 = &resid[static_cast<size_t>(k0) * stride];
        for (int j0 = 0; j0 < m; ++j0) {
            const double base = base_row[j0];
            if (base == kInf) continue;
            const double dv = total_voiced - voiced[static_cast<size_t>(j0)];
            if (dv < min_dv) continue;
            const double dev = total_res - res_k0[j0];
            double seg = dev * dev * inv2s;
            if (seg > cap) seg = cap;
            const double cost = base + seg;
            if (cost < best_total) {
                best_total = cost;
                best_k = k0;
                best_j = j0;
            }
        }
    }

    std::vector<long long> matches(static_cast<size_t>(n + 1), -1);
    if (best_k >= 1 && best_j >= 0) {
        int k = best_k;
        int j = best_j;
        while (k > 0 && j >= 0 && k < n) {
            matches[static_cast<size_t>(k)] = j;
            const size_t idx = static_cast<size_t>(k) * stride + static_cast<size_t>(j);
            const int pk = prev_k[idx];
            const int pj = prev_j[idx];
            if (pk <= 0) break;
            k = pk;
            j = pj;
        }
    }
    PyObject* result = PyList_New(n + 1);
    if (!result) return nullptr;
    for (int k = 0; k <= n; ++k) {
        PyObject* value = PyLong_FromLongLong(matches[static_cast<size_t>(k)]);
        if (!value) {
            Py_DECREF(result);
            return nullptr;
        }
        PyList_SET_ITEM(result, k, value);
    }
    return result;
}

PyObject* reconstruct_boundaries(PyObject* /*self*/, PyObject* args) {
    PyObject* weights_obj = nullptr;
    double rate = 0.0;
    double total_voiced = 0.0;
    int speech_start = 0;
    int speech_end = 0;
    int chunk_start = 0;
    int chunk_end = 0;
    PyObject* speech_obj = nullptr;
    PyObject* matches_obj = nullptr;
    PyObject* candidates_obj = nullptr;
    PyObject* valley_times_obj = nullptr;
    PyObject* valley_offsets_obj = nullptr;
    if (!PyArg_ParseTuple(args, "OddiiiiOOOOO", &weights_obj, &rate, &total_voiced,
                          &speech_start, &speech_end, &chunk_start, &chunk_end,
                          &speech_obj, &matches_obj, &candidates_obj, &valley_times_obj, &valley_offsets_obj)) {
        return nullptr;
    }
    if (!parse_sequence(weights_obj, "weights") || !parse_sequence(speech_obj, "speech")
        || !parse_sequence(matches_obj, "matches") || !parse_sequence(candidates_obj, "candidates")
        || !parse_sequence(valley_times_obj, "valley_times") || !parse_sequence(valley_offsets_obj, "valley_offsets")) {
        return nullptr;
    }

    PyObject* weights_seq = PySequence_Fast(weights_obj, "weights must be a sequence");
    if (!weights_seq) return nullptr;
    const Py_ssize_t n_ssize = PySequence_Fast_GET_SIZE(weights_seq);
    const int n = static_cast<int>(n_ssize);
    std::vector<double> weights(static_cast<size_t>(n));
    for (int i = 0; i < n; ++i) {
        weights[static_cast<size_t>(i)] = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(weights_seq, i));
    }
    Py_DECREF(weights_seq);
    if (PyErr_Occurred()) return nullptr;
    if (n <= 0) {
        PyErr_SetString(PyExc_ValueError, "weights must not be empty");
        return nullptr;
    }

    std::vector<SpeechInterval> speech;
    PyObject* speech_seq = PySequence_Fast(speech_obj, "speech must be a sequence");
    if (!speech_seq) return nullptr;
    const Py_ssize_t speech_n = PySequence_Fast_GET_SIZE(speech_seq);
    speech.reserve(static_cast<size_t>(speech_n));
    for (Py_ssize_t i = 0; i < speech_n; ++i) {
        int s = 0, e = 0;
        if (!parse_pair_ints(PySequence_Fast_GET_ITEM(speech_seq, i), s, e)) {
            Py_DECREF(speech_seq);
            return nullptr;
        }
        speech.push_back({s, e});
    }
    Py_DECREF(speech_seq);
    if (speech.empty()) Py_RETURN_NONE;

    PyObject* matches_seq = PySequence_Fast(matches_obj, "matches must be a sequence");
    if (!matches_seq) return nullptr;
    if (PySequence_Fast_GET_SIZE(matches_seq) < n + 1) {
        Py_DECREF(matches_seq);
        PyErr_SetString(PyExc_ValueError, "matches length mismatch");
        return nullptr;
    }
    std::vector<int> matches(static_cast<size_t>(n + 1), -1);
    for (int k = 0; k <= n; ++k) {
        matches[static_cast<size_t>(k)] = static_cast<int>(PyLong_AsLongLong(PySequence_Fast_GET_ITEM(matches_seq, k)));
    }
    Py_DECREF(matches_seq);
    if (PyErr_Occurred()) return nullptr;

    PyObject* cand_seq = PySequence_Fast(candidates_obj, "candidates must be a sequence");
    if (!cand_seq) return nullptr;
    const Py_ssize_t cand_len = PySequence_Fast_GET_SIZE(cand_seq);
    std::vector<Candidate> candidates(static_cast<size_t>(cand_len));
    for (Py_ssize_t i = 0; i < cand_len; ++i) {
        if (!parse_candidate_tuple(PySequence_Fast_GET_ITEM(cand_seq, i), candidates[static_cast<size_t>(i)])) {
            Py_DECREF(cand_seq);
            return nullptr;
        }
    }
    Py_DECREF(cand_seq);

    PyObject* vt_seq = PySequence_Fast(valley_times_obj, "valley_times must be a sequence");
    if (!vt_seq) return nullptr;
    const Py_ssize_t valley_n = PySequence_Fast_GET_SIZE(vt_seq);
    std::vector<int> valley_times(static_cast<size_t>(valley_n));
    for (Py_ssize_t i = 0; i < valley_n; ++i) {
        valley_times[static_cast<size_t>(i)] = static_cast<int>(PyLong_AsLongLong(PySequence_Fast_GET_ITEM(vt_seq, i)));
    }
    Py_DECREF(vt_seq);
    if (PyErr_Occurred()) return nullptr;

    PyObject* vo_seq = PySequence_Fast(valley_offsets_obj, "valley_offsets must be a sequence");
    if (!vo_seq) return nullptr;
    if (PySequence_Fast_GET_SIZE(vo_seq) != valley_n) {
        Py_DECREF(vo_seq);
        PyErr_SetString(PyExc_ValueError, "valley offsets length mismatch");
        return nullptr;
    }
    std::vector<double> valley_offsets(static_cast<size_t>(valley_n));
    for (Py_ssize_t i = 0; i < valley_n; ++i) {
        valley_offsets[static_cast<size_t>(i)] = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(vo_seq, i));
    }
    Py_DECREF(vo_seq);
    if (PyErr_Occurred()) return nullptr;

    std::vector<double> cum(static_cast<size_t>(n + 1), 0.0);
    for (int i = 0; i < n; ++i) cum[static_cast<size_t>(i + 1)] = cum[static_cast<size_t>(i)] + weights[static_cast<size_t>(i)];
    const std::vector<double> speech_prefix = build_speech_prefix(speech);
    bool valleys_sorted = true;
    for (size_t vi = 1; vi < valley_times.size(); ++vi) {
        if (valley_times[vi] < valley_times[vi - 1]) {
            valleys_sorted = false;
            break;
        }
    }

    std::vector<int> pos_end(static_cast<size_t>(n + 1), -1);
    std::vector<int> pos_start(static_cast<size_t>(n + 1), -1);
    std::vector<double> voiced(static_cast<size_t>(n + 1), 0.0);
    pos_end[0] = pos_start[0] = speech_start;
    voiced[0] = 0.0;
    pos_end[static_cast<size_t>(n)] = pos_start[static_cast<size_t>(n)] = speech_end;
    voiced[static_cast<size_t>(n)] = total_voiced;
    for (int k = 1; k < n; ++k) {
        const int j = matches[static_cast<size_t>(k)];
        if (j < 0 || static_cast<size_t>(j) >= candidates.size()) continue;
        const Candidate& c = candidates[static_cast<size_t>(j)];
        pos_end[static_cast<size_t>(k)] = c.start_ms;
        pos_start[static_cast<size_t>(k)] = c.end_ms;
        voiced[static_cast<size_t>(k)] = c.voiced_offset;
    }

    std::vector<int> keys;
    keys.reserve(static_cast<size_t>(n + 2));
    keys.push_back(0);
    for (int k = 1; k < n; ++k) {
        if (matches[static_cast<size_t>(k)] >= 0) keys.push_back(k);
    }
    keys.push_back(n);

    std::vector<unsigned char> used(valley_times.size(), 0);
    for (size_t span_i = 0; span_i + 1 < keys.size(); ++span_i) {
        const int left = keys[span_i];
        const int right = keys[span_i + 1];
        if (right - left <= 1) continue;
        const double v0 = voiced[static_cast<size_t>(left)];
        const double v1 = voiced[static_cast<size_t>(right)];
        const double w0 = cum[static_cast<size_t>(left)];
        const double w1 = cum[static_cast<size_t>(right)];
        if (w1 <= w0) continue;
        const int next_anchor_time = pos_end[static_cast<size_t>(right)] >= 0
            ? pos_end[static_cast<size_t>(right)] : speech_end;
        for (int k = left + 1; k < right; ++k) {
            const double fraction = (cum[static_cast<size_t>(k)] - w0) / (w1 - w0);
            double v = v0 + (v1 - v0) * fraction;
            v = std::min(total_voiced, std::max(0.0, v));
            auto bounds = time_bounds_fast(speech, speech_prefix, v);
            int end_t = bounds.first;
            int start_t = bounds.second;
            if (!valley_times.empty() && end_t == start_t) {
                const double expected_block_ms = std::max(1.0, rate * weights[static_cast<size_t>(k - 1)]);
                const double tolerance = std::min(320.0, std::max(120.0, expected_block_ms * 0.25));
                const int previous = pos_start[static_cast<size_t>(k - 1)] >= 0
                    ? pos_start[static_cast<size_t>(k - 1)] : speech_start;
                const int low = previous + 20;
                const int next_limit = std::min(next_anchor_time, speech_end);
                const int high = std::min(next_limit, end_t + static_cast<int>(tolerance)) - 20;
                int best_idx = -1;
                double best_dist = tolerance + 1e-6;
                size_t vi_begin = 0;
                if (valleys_sorted) {
                    // 谷值时间有序：只扫描 (low, high) 窗口内的谷值
                    vi_begin = static_cast<size_t>(std::upper_bound(valley_times.begin(), valley_times.end(), low) - valley_times.begin());
                }
                for (size_t vi = vi_begin; vi < valley_times.size(); ++vi) {
                    const int t = valley_times[vi];
                    if (valleys_sorted && t >= high) break;
                    if (used[vi]) continue;
                    if (t <= low || t >= high) continue;
                    const double dist = std::fabs(static_cast<double>(t - end_t));
                    if (dist < best_dist) {
                        best_dist = dist;
                        best_idx = static_cast<int>(vi);
                    }
                }
                if (best_idx >= 0) {
                    used[static_cast<size_t>(best_idx)] = 1;
                    end_t = start_t = valley_times[static_cast<size_t>(best_idx)];
                    v = valley_offsets[static_cast<size_t>(best_idx)];
                }
            }
            if (end_t <= chunk_start - 1 || end_t > chunk_end || start_t < chunk_start || start_t > chunk_end) {
                Py_RETURN_NONE;
            }
            pos_end[static_cast<size_t>(k)] = end_t;
            pos_start[static_cast<size_t>(k)] = start_t;
            voiced[static_cast<size_t>(k)] = v;
        }
    }

    PyObject* end_list = PyList_New(n + 1);
    PyObject* start_list = PyList_New(n + 1);
    if (!end_list || !start_list) {
        Py_XDECREF(end_list);
        Py_XDECREF(start_list);
        return nullptr;
    }
    for (int k = 0; k <= n; ++k) {
        PyList_SET_ITEM(end_list, k, PyLong_FromLong(pos_end[static_cast<size_t>(k)]));
        PyList_SET_ITEM(start_list, k, PyLong_FromLong(pos_start[static_cast<size_t>(k)]));
    }
    PyObject* result = PyTuple_Pack(2, end_list, start_list);
    Py_DECREF(end_list);
    Py_DECREF(start_list);
    return result;
}

}  // namespace

PyObject* fv_timeline_build_candidates(PyObject* self, PyObject* args) { return build_candidates(self, args); }
PyObject* fv_timeline_match_pauses(PyObject* self, PyObject* args) { return match_pauses(self, args); }
PyObject* fv_timeline_reconstruct(PyObject* self, PyObject* args) { return reconstruct_boundaries(self, args); }
