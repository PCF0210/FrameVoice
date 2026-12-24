#include <Python.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <vector>

#include "native_util.h"

namespace {

constexpr double kPi = 3.14159265358979323846;

int next_power_of_two(int value) {
    int n = 1;
    while (n < value) n <<= 1;
    return n;
}

double hz_to_mel(double hz) { return 2595.0 * std::log10(1.0 + hz / 700.0); }
double mel_to_hz(double mel) { return 700.0 * (std::pow(10.0, mel / 2595.0) - 1.0); }

// 迭代式 radix-2 FFT：预先算好位反转表与旋转因子，逐帧复用时不再分配内存。
struct FftPlan {
    int n = 0;
    std::vector<int> rev;
    std::vector<double> cos_table;
    std::vector<double> sin_table;

    void init(int size) {
        n = size;
        rev.assign(static_cast<size_t>(n), 0);
        int bits = 0;
        while ((1 << bits) < n) ++bits;
        for (int i = 0; i < n; ++i) {
            int r = 0;
            for (int b = 0; b < bits; ++b) {
                if (i & (1 << b)) r |= 1 << (bits - 1 - b);
            }
            rev[static_cast<size_t>(i)] = r;
        }
        cos_table.resize(static_cast<size_t>(n / 2));
        sin_table.resize(static_cast<size_t>(n / 2));
        for (int k = 0; k < n / 2; ++k) {
            const double angle = -2.0 * kPi * static_cast<double>(k) / static_cast<double>(n);
            cos_table[static_cast<size_t>(k)] = std::cos(angle);
            sin_table[static_cast<size_t>(k)] = std::sin(angle);
        }
    }

    void transform(std::vector<double>& re, std::vector<double>& im) const {
        for (int i = 0; i < n; ++i) {
            const int j = rev[static_cast<size_t>(i)];
            if (i < j) {
                std::swap(re[static_cast<size_t>(i)], re[static_cast<size_t>(j)]);
                std::swap(im[static_cast<size_t>(i)], im[static_cast<size_t>(j)]);
            }
        }
        for (int len = 2; len <= n; len <<= 1) {
            const int half = len >> 1;
            const int step = n / len;
            for (int base = 0; base < n; base += len) {
                for (int k = 0; k < half; ++k) {
                    const double wr = cos_table[static_cast<size_t>(k * step)];
                    const double wi = sin_table[static_cast<size_t>(k * step)];
                    const int a = base + k;
                    const int b = a + half;
                    const double br = re[static_cast<size_t>(b)];
                    const double bi = im[static_cast<size_t>(b)];
                    const double tr = br * wr - bi * wi;
                    const double ti = br * wi + bi * wr;
                    re[static_cast<size_t>(b)] = re[static_cast<size_t>(a)] - tr;
                    im[static_cast<size_t>(b)] = im[static_cast<size_t>(a)] - ti;
                    re[static_cast<size_t>(a)] += tr;
                    im[static_cast<size_t>(a)] += ti;
                }
            }
        }
    }
};

struct MelFilterbank {
    int n_mels = 0;
    int bins = 0;
    std::vector<float> weights;   // n_mels * bins
    std::vector<int> band_mels;   // 落在 300–3500 Hz 的梅尔带，用于音节核包络

    void init(int n_mels_, int fft_size, int sample_rate, double fmin, double fmax) {
        n_mels = n_mels_;
        bins = fft_size / 2 + 1;
        weights.assign(static_cast<size_t>(n_mels) * static_cast<size_t>(bins), 0.0f);
        const double mel_min = hz_to_mel(fmin);
        const double mel_max = hz_to_mel(std::max(fmin + 100.0, fmax));
        std::vector<double> centers(static_cast<size_t>(n_mels + 2), 0.0);
        for (int i = 0; i < n_mels + 2; ++i) {
            centers[static_cast<size_t>(i)] = mel_to_hz(
                mel_min + (mel_max - mel_min) * static_cast<double>(i) / static_cast<double>(n_mels + 1)
            );
        }
        band_mels.clear();
        for (int m = 0; m < n_mels; ++m) {
            const double left = centers[static_cast<size_t>(m)];
            const double center = centers[static_cast<size_t>(m + 1)];
            const double right = centers[static_cast<size_t>(m + 2)];
            if (center >= 300.0 && center <= 3500.0) band_mels.push_back(m);
            float* row = &weights[static_cast<size_t>(m) * static_cast<size_t>(bins)];
            for (int k = 0; k < bins; ++k) {
                const double f = static_cast<double>(k) * static_cast<double>(sample_rate) / static_cast<double>(fft_size);
                double w = 0.0;
                if (f > left && f < right) {
                    if (f <= center) {
                        w = (f - left) / std::max(1e-9, center - left);
                    } else {
                        w = (right - f) / std::max(1e-9, right - center);
                    }
                }
                row[k] = static_cast<float>(w);
            }
        }
        if (band_mels.empty()) {
            for (int m = 0; m < n_mels; ++m) band_mels.push_back(m);
        }
    }
};

struct NucleusPeak {
    int frame = 0;
    double prominence = 0.0;
};

}  // namespace

// analyze_acoustic(pcm, sample_rate=8000, hop_ms=10, win_ms=25, n_mels=24,
//                  min_prominence_db=2.0, min_sep_ms=90)
// 返回 (db_f32, flux_f32, flatness_f32, band_db_f32, active_bytes, nucleus_times, nucleus_strengths, hop_ms, frame_count)
PyObject* fv_analyze_acoustic(PyObject* /*self*/, PyObject* args) {
    Py_buffer view;
    int sample_rate = 8000;
    int hop_ms = 10;
    int win_ms = 25;
    int n_mels = 24;
    double min_prominence_db = 2.0;
    int min_sep_ms = 90;
    if (!PyArg_ParseTuple(args, "y*i|iiidi", &view, &sample_rate, &hop_ms, &win_ms, &n_mels,
                          &min_prominence_db, &min_sep_ms)) {
        return nullptr;
    }
    const Py_ssize_t total = view.len / static_cast<Py_ssize_t>(sizeof(std::int16_t));
    if (sample_rate <= 0 || hop_ms <= 0 || win_ms <= 0 || n_mels < 4 || n_mels > 128 || min_sep_ms < 0) {
        PyBuffer_Release(&view);
        PyErr_SetString(PyExc_ValueError, "invalid acoustic analysis parameters");
        return nullptr;
    }
    if (total <= 0) {
        PyBuffer_Release(&view);
        PyObject* empty_db = PyBytes_FromStringAndSize("", 0);
        PyObject* empty_flux = PyBytes_FromStringAndSize("", 0);
        PyObject* empty_flat = PyBytes_FromStringAndSize("", 0);
        PyObject* empty_band = PyBytes_FromStringAndSize("", 0);
        PyObject* empty_active = PyBytes_FromStringAndSize("", 0);
        PyObject* times = PyList_New(0);
        PyObject* strengths = PyList_New(0);
        return Py_BuildValue("(NNNNNNNii)", empty_db, empty_flux, empty_flat, empty_band, empty_active, times, strengths, hop_ms, 0);
    }
    std::vector<std::int16_t> samples(static_cast<size_t>(total));
    std::memcpy(samples.data(), view.buf, static_cast<size_t>(total) * sizeof(std::int16_t));
    PyBuffer_Release(&view);

    const int hop_samples = std::max(1, sample_rate * hop_ms / 1000);
    const int win_samples = std::max(hop_samples, sample_rate * win_ms / 1000);
    const int fft_size = next_power_of_two(win_samples);
    const int bins = fft_size / 2 + 1;
    const int frame_count = static_cast<int>((total + hop_samples - 1) / hop_samples);

    std::vector<double> window(static_cast<size_t>(win_samples), 1.0);
    for (int i = 0; i < win_samples; ++i) {
        window[static_cast<size_t>(i)] = 0.5 - 0.5 * std::cos(2.0 * kPi * static_cast<double>(i) / std::max(1, win_samples - 1));
    }
    FftPlan fft;
    fft.init(fft_size);
    MelFilterbank mel;
    mel.init(n_mels, fft_size, sample_rate, 80.0, std::min(3800.0, static_cast<double>(sample_rate) * 0.475));

    std::vector<float> db(static_cast<size_t>(frame_count), 0.0f);
    std::vector<float> flux(static_cast<size_t>(frame_count), 0.0f);
    std::vector<float> flatness(static_cast<size_t>(frame_count), 0.0f);
    std::vector<float> band_db(static_cast<size_t>(frame_count), -120.0f);
    std::vector<double> re(static_cast<size_t>(fft_size), 0.0);
    std::vector<double> im(static_cast<size_t>(fft_size), 0.0);
    std::vector<double> power(static_cast<size_t>(bins), 0.0);
    std::vector<double> prev_logmel(static_cast<size_t>(n_mels), 0.0);
    std::vector<double> logmel(static_cast<size_t>(n_mels), 0.0);
    std::vector<std::uint8_t> is_band(static_cast<size_t>(n_mels), 0);
    for (int m : mel.band_mels) is_band[static_cast<size_t>(m)] = 1;
    double peak_db = -1e9;

    Py_BEGIN_ALLOW_THREADS
    for (int fi = 0; fi < frame_count; ++fi) {
        const long long start = static_cast<long long>(fi) * hop_samples;
        double sum_sq = 0.0;
        for (int n = 0; n < win_samples; ++n) {
            const long long idx = start + n;
            const double v = idx < total ? static_cast<double>(samples[static_cast<size_t>(idx)]) : 0.0;
            sum_sq += v * v;
        }
        const double rms = std::sqrt(sum_sq / static_cast<double>(win_samples));
        const double level = 20.0 * std::log10(std::max(rms, 1.0) / 32768.0);
        db[static_cast<size_t>(fi)] = static_cast<float>(level);
        if (level > peak_db) peak_db = level;

        std::fill(re.begin(), re.end(), 0.0);
        std::fill(im.begin(), im.end(), 0.0);
        for (int n = 0; n < win_samples; ++n) {
            const long long idx = start + n;
            if (idx >= total) break;
            const double v = static_cast<double>(samples[static_cast<size_t>(idx)]) / 32768.0;
            re[static_cast<size_t>(n)] = v * window[static_cast<size_t>(n)];
        }
        fft.transform(re, im);
        for (int k = 0; k < bins; ++k) {
            power[static_cast<size_t>(k)] = re[static_cast<size_t>(k)] * re[static_cast<size_t>(k)]
                                          + im[static_cast<size_t>(k)] * im[static_cast<size_t>(k)];
        }
        // 谱平坦度：几何均值 / 算术均值（排除 DC 与 Nyquist），语音谐波结构低、宽带噪声接近 1。
        double log_sum = 0.0;
        double lin_sum = 0.0;
        for (int k = 1; k + 1 < bins; ++k) {
            const double p = power[static_cast<size_t>(k)] + 1e-12;
            log_sum += std::log(p);
            lin_sum += p;
        }
        const double inner_bins = static_cast<double>(std::max(1, bins - 2));
        const double arith = lin_sum / inner_bins;
        flatness[static_cast<size_t>(fi)] = arith > 0.0
            ? static_cast<float>(std::min(1.0, std::exp(log_sum / inner_bins) / arith))
            : 0.0f;

        double band_sum = 0.0;
        for (int m = 0; m < n_mels; ++m) {
            const float* wrow = &mel.weights[static_cast<size_t>(m) * static_cast<size_t>(bins)];
            double energy = 0.0;
            for (int k = 0; k < bins; ++k) {
                energy += power[static_cast<size_t>(k)] * static_cast<double>(wrow[k]);
            }
            logmel[static_cast<size_t>(m)] = std::log(std::max(energy, 1e-12));
            if (is_band[static_cast<size_t>(m)]) band_sum += energy;
        }
        if (fi > 0) {
            double diff = 0.0;
            for (int m = 0; m < n_mels; ++m) {
                const double delta = logmel[static_cast<size_t>(m)] - prev_logmel[static_cast<size_t>(m)];
                if (delta > 0.0) diff += delta;
            }
            flux[static_cast<size_t>(fi)] = static_cast<float>(diff / static_cast<double>(n_mels));
        }
        prev_logmel.swap(logmel);
        band_db[static_cast<size_t>(fi)] = static_cast<float>(10.0 * std::log10(std::max(band_sum, 1e-12)));
    }
    Py_END_ALLOW_THREADS

    const double threshold = std::max(-60.0, peak_db - 38.0);
    std::vector<std::uint8_t> active(static_cast<size_t>(frame_count), 0);
    for (int i = 0; i < frame_count; ++i) {
        // 噪声门：能量够高且谱平坦度不过高（实测白噪声约 0.48–0.68，
        // 谐波语音在 20dB SNR 时约 0.01、5dB SNR 时约 0.2，取 0.40 为界）。
        const bool voiced_energy = db[static_cast<size_t>(i)] >= threshold;
        const bool tonal = flatness[static_cast<size_t>(i)] <= 0.40f;
        active[static_cast<size_t>(i)] = (voiced_energy && tonal) ? 1 : 0;
    }

    // 音节核：语音频带对数能量平滑后找局部峰，要求显著度足够并做最小间隔抑制。
    const int smooth_half = std::max(1, 25 / hop_ms);
    const int peak_half = std::max(2, 200 / hop_ms);
    std::vector<double> env(static_cast<size_t>(frame_count), 0.0);
    for (int i = 0; i < frame_count; ++i) {
        const int lo = std::max(0, i - smooth_half);
        const int hi = std::min(frame_count - 1, i + smooth_half);
        double sum = 0.0;
        for (int j = lo; j <= hi; ++j) sum += band_db[static_cast<size_t>(j)];
        env[static_cast<size_t>(i)] = sum / static_cast<double>(hi - lo + 1);
    }
    std::vector<NucleusPeak> candidates;
    for (int i = 1; i + 1 < frame_count; ++i) {
        if (!active[static_cast<size_t>(i)]) continue;
        const double center = env[static_cast<size_t>(i)];
        if (center < env[static_cast<size_t>(i - 1)] || center <= env[static_cast<size_t>(i + 1)]) continue;
        double left_min = center;
        for (int j = std::max(0, i - peak_half); j < i; ++j) {
            left_min = std::min(left_min, env[static_cast<size_t>(j)]);
        }
        double right_min = center;
        for (int j = i + 1; j <= std::min(frame_count - 1, i + peak_half); ++j) {
            right_min = std::min(right_min, env[static_cast<size_t>(j)]);
        }
        const double prominence = center - std::max(left_min, right_min);
        if (prominence < min_prominence_db) continue;
        candidates.push_back({i, prominence});
    }
    std::vector<int> order(candidates.size());
    for (size_t i = 0; i < order.size(); ++i) order[i] = static_cast<int>(i);
    std::stable_sort(order.begin(), order.end(), [&](int a, int b) {
        return candidates[static_cast<size_t>(a)].prominence > candidates[static_cast<size_t>(b)].prominence;
    });
    std::vector<std::uint8_t> accepted(candidates.size(), 0);
    std::vector<int> accepted_times;  // 始终有序，便于二分检查最小间隔
    for (int idx : order) {
        const int frame = candidates[static_cast<size_t>(idx)].frame;
        const int time_ms = frame * hop_ms;
        auto pos = std::lower_bound(accepted_times.begin(), accepted_times.end(), time_ms);
        bool clash = false;
        if (pos != accepted_times.end() && *pos - time_ms < min_sep_ms) clash = true;
        if (!clash && pos != accepted_times.begin() && time_ms - *(pos - 1) < min_sep_ms) clash = true;
        if (clash) continue;
        accepted[static_cast<size_t>(idx)] = 1;
        accepted_times.insert(pos, time_ms);
    }
    std::vector<int> nucleus_times;
    std::vector<double> nucleus_strengths;
    for (size_t i = 0; i < candidates.size(); ++i) {
        if (!accepted[i]) continue;
        nucleus_times.push_back(candidates[i].frame * hop_ms);
        nucleus_strengths.push_back(candidates[i].prominence);
    }

    PyObject* db_bytes = bytes_from_floats(db);
    PyObject* flux_bytes = bytes_from_floats(flux);
    PyObject* flat_bytes = bytes_from_floats(flatness);
    PyObject* band_bytes = bytes_from_floats(band_db);
    PyObject* active_bytes = PyBytes_FromStringAndSize(
        reinterpret_cast<const char*>(active.data()), static_cast<Py_ssize_t>(active.size())
    );
    PyObject* times_list = PyList_New(static_cast<Py_ssize_t>(nucleus_times.size()));
    PyObject* strengths_list = PyList_New(static_cast<Py_ssize_t>(nucleus_strengths.size()));
    if (!db_bytes || !flux_bytes || !flat_bytes || !band_bytes || !active_bytes || !times_list || !strengths_list) {
        Py_XDECREF(db_bytes); Py_XDECREF(flux_bytes); Py_XDECREF(flat_bytes); Py_XDECREF(band_bytes);
        Py_XDECREF(active_bytes); Py_XDECREF(times_list); Py_XDECREF(strengths_list);
        return nullptr;
    }
    for (size_t i = 0; i < nucleus_times.size(); ++i) {
        PyList_SET_ITEM(times_list, static_cast<Py_ssize_t>(i), PyLong_FromLong(nucleus_times[i]));
        PyList_SET_ITEM(strengths_list, static_cast<Py_ssize_t>(i), PyFloat_FromDouble(nucleus_strengths[i]));
    }
    return Py_BuildValue(
        "(NNNNNNNii)", db_bytes, flux_bytes, flat_bytes, band_bytes, active_bytes,
        times_list, strengths_list, hop_ms, frame_count
    );
}
