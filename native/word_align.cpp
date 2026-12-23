#include <Python.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

namespace {

long long py_round_to_ll(double value) {
    const double low = std::floor(value);
    const double frac = value - low;
    if (frac < 0.5) return static_cast<long long>(low);
    if (frac > 0.5) return static_cast<long long>(low) + 1;
    const long long integer = static_cast<long long>(low);
    return (integer % 2 == 0) ? integer : integer + 1;
}

struct WordTiming {
    int start_ms = 0;
    int end_ms = 0;
    bool snapped = false;
};

bool parse_int_list(PyObject* obj, const char* name, std::vector<int>& out) {
    if (!PySequence_Check(obj) || PyUnicode_Check(obj) || PyBytes_Check(obj)) {
        PyErr_Format(PyExc_TypeError, "%s must be a sequence", name);
        return false;
    }
    PyObject* seq = PySequence_Fast(obj, "expected a sequence");
    if (!seq) return false;
    const Py_ssize_t n = PySequence_Fast_GET_SIZE(seq);
    out.resize(static_cast<size_t>(n));
    for (Py_ssize_t i = 0; i < n; ++i) {
        out[static_cast<size_t>(i)] = static_cast<int>(PyLong_AsLongLong(PySequence_Fast_GET_ITEM(seq, i)));
    }
    Py_DECREF(seq);
    return !PyErr_Occurred();
}

}  // namespace

PyObject* fv_align_words_cues(PyObject* /*self*/, PyObject* args) {
    PyObject* starts_obj = nullptr;
    PyObject* ends_obj = nullptr;
    PyObject* weights_obj = nullptr;
    PyObject* valleys_obj = nullptr;
    int max_snap_ms = 180;
    if (!PyArg_ParseTuple(args, "OOOOi", &starts_obj, &ends_obj, &weights_obj, &valleys_obj, &max_snap_ms)) {
        return nullptr;
    }
    std::vector<int> cue_starts;
    std::vector<int> cue_ends;
    std::vector<int> valley_times;
    if (!parse_int_list(starts_obj, "cue_starts", cue_starts)
        || !parse_int_list(ends_obj, "cue_ends", cue_ends)
        || !parse_int_list(valleys_obj, "valley_times", valley_times)) {
        return nullptr;
    }
    if (!PySequence_Check(weights_obj) || PyUnicode_Check(weights_obj) || PyBytes_Check(weights_obj)) {
        PyErr_SetString(PyExc_TypeError, "cue_weights must be a sequence");
        return nullptr;
    }
    PyObject* weights_seq = PySequence_Fast(weights_obj, "cue_weights must be a sequence");
    if (!weights_seq) return nullptr;
    const Py_ssize_t cue_count = PySequence_Fast_GET_SIZE(weights_seq);
    if (static_cast<Py_ssize_t>(cue_starts.size()) != cue_count
        || static_cast<Py_ssize_t>(cue_ends.size()) != cue_count) {
        Py_DECREF(weights_seq);
        PyErr_SetString(PyExc_ValueError, "cue arrays length mismatch");
        return nullptr;
    }

    PyObject* result = PyList_New(cue_count);
    if (!result) {
        Py_DECREF(weights_seq);
        return nullptr;
    }

    for (Py_ssize_t ci = 0; ci < cue_count; ++ci) {
        PyObject* weights_item = PySequence_Fast_GET_ITEM(weights_seq, ci);
        PyObject* token_seq = PySequence_Fast(weights_item, "cue weights must be a sequence");
        if (!token_seq) {
            Py_DECREF(weights_seq);
            Py_DECREF(result);
            return nullptr;
        }
        const Py_ssize_t count_ssize = PySequence_Fast_GET_SIZE(token_seq);
        const int count = static_cast<int>(count_ssize);
        if (count <= 0) {
            Py_DECREF(token_seq);
            PyObject* empty = PyList_New(0);
            if (!empty) {
                Py_DECREF(weights_seq);
                Py_DECREF(result);
                return nullptr;
            }
            PyList_SET_ITEM(result, ci, empty);
            continue;
        }
        std::vector<double> weights(static_cast<size_t>(count));
        for (int i = 0; i < count; ++i) {
            weights[static_cast<size_t>(i)] = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(token_seq, i));
        }
        Py_DECREF(token_seq);
        if (PyErr_Occurred()) {
            Py_DECREF(weights_seq);
            Py_DECREF(result);
            return nullptr;
        }

        const int cue_start = cue_starts[static_cast<size_t>(ci)];
        const int cue_end = cue_ends[static_cast<size_t>(ci)];
        const int span = std::max(0, cue_end - cue_start);
        double total_weight = 0.0;
        for (double w : weights) total_weight += w;
        total_weight = std::max(0.001, total_weight);

        std::vector<int> bounds(static_cast<size_t>(count + 1), 0);
        bounds[0] = cue_start;
        double cumulative = 0.0;
        for (int i = 0; i < count - 1; ++i) {
            cumulative += weights[static_cast<size_t>(i)];
            int target = cue_start + static_cast<int>(py_round_to_ll(span * cumulative / total_weight));
            if (span >= count) {
                target = std::max(bounds[static_cast<size_t>(i)] + 1,
                                  std::min(cue_end - (count - 1 - i), target));
            } else {
                target = std::max(bounds[static_cast<size_t>(i)], std::min(cue_end, target));
            }
            bounds[static_cast<size_t>(i + 1)] = target;
        }
        bounds[static_cast<size_t>(count)] = std::max(bounds[static_cast<size_t>(count - 1)], cue_end);
        std::vector<unsigned char> snapped(static_cast<size_t>(count), 0);

        if (!valley_times.empty() && count > 1 && span >= count * 2) {
            const int min_gap = std::max(1, std::min(60, span / std::max(2, count * 3)));
            const int tolerance = std::max(
                18,
                std::min(180, std::min(max_snap_ms, std::max(1, span / std::max(2, count)) * 2 / 3))
            );
            std::vector<int> available;
            available.reserve(valley_times.size());
            for (int t : valley_times) {
                if (cue_start < t && t < cue_end) available.push_back(t);
            }
            std::vector<unsigned char> used(available.size(), 0);
            int previous = cue_start;
            for (int boundary_idx = 1; boundary_idx < count; ++boundary_idx) {
                const int remaining_after = count - 1 - boundary_idx;
                const int low = previous + min_gap;
                const int high = cue_end - min_gap * (remaining_after + 1);
                const int target = bounds[static_cast<size_t>(boundary_idx)];
                int best_idx = -1;
                double best_distance = static_cast<double>(tolerance) + 1e-9;
                if (low <= high) {
                    for (size_t vi = 0; vi < available.size(); ++vi) {
                        if (used[vi]) continue;
                        const int t = available[vi];
                        if (t < low || t > high) continue;
                        const double distance = std::fabs(static_cast<double>(t - target));
                        if (distance <= best_distance) {
                            best_distance = distance;
                            best_idx = static_cast<int>(vi);
                        }
                    }
                }
                if (best_idx >= 0 && best_distance <= static_cast<double>(tolerance)) {
                    used[static_cast<size_t>(best_idx)] = 1;
                    bounds[static_cast<size_t>(boundary_idx)] = available[static_cast<size_t>(best_idx)];
                    snapped[static_cast<size_t>(boundary_idx)] = 1;
                }
                bounds[static_cast<size_t>(boundary_idx)] = std::max(
                    previous + 1,
                    std::min(cue_end - remaining_after, bounds[static_cast<size_t>(boundary_idx)])
                );
                previous = bounds[static_cast<size_t>(boundary_idx)];
            }
        }

        PyObject* cue_list = PyList_New(count);
        if (!cue_list) {
            Py_DECREF(weights_seq);
            Py_DECREF(result);
            return nullptr;
        }
        for (int idx = 0; idx < count; ++idx) {
            int word_start = bounds[static_cast<size_t>(idx)];
            int word_end = bounds[static_cast<size_t>(idx + 1)];
            if (span >= count) {
                word_end = std::max(word_start + 1, word_end);
                if (idx + 1 < count) word_end = std::min(word_end, cue_end - (count - 1 - idx));
            } else {
                word_end = std::max(word_start, word_end);
            }
            if (idx + 1 < count) bounds[static_cast<size_t>(idx + 1)] = word_end;
            if (idx == count - 1) word_end = std::max(word_start, cue_end);
            PyObject* item = Py_BuildValue("(iiO)", word_start, word_end,
                                           snapped[static_cast<size_t>(idx)] ? Py_True : Py_False);
            if (!item) {
                Py_DECREF(cue_list);
                Py_DECREF(weights_seq);
                Py_DECREF(result);
                return nullptr;
            }
            PyList_SET_ITEM(cue_list, idx, item);
        }
        PyList_SET_ITEM(result, ci, cue_list);
    }
    Py_DECREF(weights_seq);
    return result;
}
