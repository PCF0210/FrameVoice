#include <Python.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <tuple>
#include <vector>

#include "native_util.h"

static PyObject* build_waveform_pyramid(PyObject* /*self*/, PyObject* args) {
    Py_buffer peaks_view, rms_view, active_view;
    if (!PyArg_ParseTuple(args, "y*y*y*", &peaks_view, &rms_view, &active_view)) return nullptr;
    const Py_ssize_t n = peaks_view.len / static_cast<Py_ssize_t>(sizeof(float));
    if (n <= 0 || rms_view.len / static_cast<Py_ssize_t>(sizeof(float)) != n || active_view.len != n) {
        PyBuffer_Release(&peaks_view); PyBuffer_Release(&rms_view); PyBuffer_Release(&active_view);
        PyErr_SetString(PyExc_ValueError, "waveform buffers length mismatch");
        return nullptr;
    }
    std::vector<float> peaks(static_cast<size_t>(n));
    std::vector<float> rms(static_cast<size_t>(n));
    std::vector<std::uint8_t> active(static_cast<size_t>(n));
    std::memcpy(peaks.data(), peaks_view.buf, peaks_view.len);
    std::memcpy(rms.data(), rms_view.buf, rms_view.len);
    std::memcpy(active.data(), active_view.buf, active_view.len);
    PyBuffer_Release(&peaks_view); PyBuffer_Release(&rms_view); PyBuffer_Release(&active_view);
    PyObject* result = PyList_New(0);
    if (!result) return nullptr;
    while (!peaks.empty()) {
        PyObject* p_bytes = bytes_from_floats(peaks);
        PyObject* r_bytes = bytes_from_floats(rms);
        PyObject* a_bytes = PyBytes_FromStringAndSize(
            reinterpret_cast<const char*>(active.data()), static_cast<Py_ssize_t>(active.size())
        );
        PyObject* item = Py_BuildValue("(NNN)", p_bytes, r_bytes, a_bytes);
        if (!item) { Py_DECREF(result); return nullptr; }
        if (PyList_Append(result, item) < 0) { Py_DECREF(item); Py_DECREF(result); return nullptr; }
        Py_DECREF(item);
        if (peaks.size() == 1) break;
        const size_t next_n = (peaks.size() + 1) / 2;
        std::vector<float> next_p(next_n), next_r(next_n);
        std::vector<std::uint8_t> next_a(next_n, 0);
        for (size_t i = 0; i < next_n; ++i) {
            const size_t a = i * 2, b = std::min(a + 1, peaks.size() - 1);
            next_p[i] = std::max(peaks[a], peaks[b]);
            next_r[i] = std::max(rms[a], rms[b]);
            next_a[i] = active[a] | active[b];
        }
        peaks.swap(next_p); rms.swap(next_r); active.swap(next_a);
    }
    return result;
}

static PyObject* find_energy_valleys(PyObject* /*self*/, PyObject* args) {
    Py_buffer view;
    int frame_ms, start_ms, end_ms, win, min_sep_ms;
    double min_drop_db;
    if (!PyArg_ParseTuple(args, "y*iiiiid", &view, &frame_ms, &start_ms, &end_ms, &win, &min_sep_ms, &min_drop_db)) {
        return nullptr;
    }
    const Py_ssize_t n = view.len / static_cast<Py_ssize_t>(sizeof(double));
    if (frame_ms <= 0 || n < 5) {
        PyBuffer_Release(&view);
        return PyList_New(0);
    }
    const auto* levels = static_cast<const double*>(view.buf);
    const Py_ssize_t first = std::max<Py_ssize_t>(2, start_ms / frame_ms);
    const Py_ssize_t last = std::min<Py_ssize_t>(n - 3, static_cast<Py_ssize_t>(std::ceil(end_ms / static_cast<double>(frame_ms))) - 1);
    std::vector<std::pair<int, double>> candidates;
    if (last >= first) {
        Py_BEGIN_ALLOW_THREADS
        for (Py_ssize_t i = first; i <= last; ++i) {
            const double center = levels[i];
            if (center > levels[i - 1] + 1e-6 || center > levels[i + 1] + 1e-6) continue;
            double left_peak = -1e300;
            for (Py_ssize_t j = std::max<Py_ssize_t>(0, i - win); j < i; ++j) left_peak = std::max(left_peak, levels[j]);
            double right_peak = -1e300;
            for (Py_ssize_t j = i + 1; j < std::min<Py_ssize_t>(n, i + win + 1); ++j) right_peak = std::max(right_peak, levels[j]);
            const double drop = std::min(left_peak, right_peak) - center;
            if (drop < min_drop_db) continue;
            const int time_ms = static_cast<int>(i * frame_ms + frame_ms / 2);
            if (time_ms >= start_ms + 60 && time_ms <= end_ms - 60) candidates.emplace_back(time_ms, center);
        }
        Py_END_ALLOW_THREADS
    }
    PyBuffer_Release(&view);
    std::vector<std::pair<int, double>> filtered;
    for (const auto& item : candidates) {
        if (!filtered.empty() && item.first - filtered.back().first < min_sep_ms) {
            if (item.second < filtered.back().second) filtered.back() = item;
        } else {
            filtered.push_back(item);
        }
    }
    PyObject* result = PyList_New(static_cast<Py_ssize_t>(filtered.size()));
    if (!result) return nullptr;
    for (size_t i = 0; i < filtered.size(); ++i) {
        PyObject* pair = Py_BuildValue("(id)", filtered[i].first, filtered[i].second);
        if (!pair) {
            Py_DECREF(result);
            return nullptr;
        }
        PyList_SET_ITEM(result, static_cast<Py_ssize_t>(i), pair);
    }
    return result;
}

static PyObject* find_energy_pauses(PyObject* /*self*/, PyObject* args) {
    Py_buffer view;
    int frame_ms = 0, start_ms = 0, end_ms = 0, min_duration_ms = 80;
    int deep_duration_ms = 20;
    double relative_drop_db = 36.0, floor_db = -62.0, min_depth_db = 12.0, deep_depth_db = 70.0;
    if (!PyArg_ParseTuple(args, "y*iiiidddid", &view, &frame_ms, &start_ms, &end_ms,
                          &min_duration_ms, &relative_drop_db, &floor_db, &min_depth_db,
                          &deep_duration_ms, &deep_depth_db)) {
        return nullptr;
    }
    if (frame_ms <= 0) {
        PyBuffer_Release(&view);
        return PyList_New(0);
    }
    const Py_ssize_t n = view.len / static_cast<Py_ssize_t>(sizeof(double));
    if (n <= 0) {
        PyBuffer_Release(&view);
        return PyList_New(0);
    }
    const auto* levels = static_cast<const double*>(view.buf);
    const long long f0_ll = start_ms >= 0 ? static_cast<long long>(start_ms) / frame_ms : 0;
    const int f0 = static_cast<int>(std::max<long long>(0, f0_ll));
    const int f1 = static_cast<int>(std::min<long long>(
        n, static_cast<long long>(std::ceil(static_cast<double>(end_ms) / static_cast<double>(frame_ms)))));
    if (f1 <= f0) {
        PyBuffer_Release(&view);
        return PyList_New(0);
    }
    double peak_db = levels[f0];
    for (int i = f0 + 1; i < f1; ++i) peak_db = std::max(peak_db, levels[i]);
    const double threshold = std::max(peak_db - relative_drop_db, floor_db);
    std::vector<std::tuple<int, int, double, double>> raw;
    int i = f0;
    while (i < f1) {
        if (levels[i] <= threshold) {
            int j = i;
            double minimum = levels[i];
            while (j + 1 < f1 && levels[j + 1] <= threshold) {
                ++j;
                minimum = std::min(minimum, levels[j]);
            }
            int s = std::max(start_ms, i * frame_ms);
            int e = std::min(end_ms, (j + 1) * frame_ms);
            if (j + 1 >= n) e = end_ms;
            const int dur = e - s;
            const double depth = peak_db - minimum;
            if ((dur >= min_duration_ms && depth >= min_depth_db)
                || (dur >= deep_duration_ms && depth >= deep_depth_db)) {
                raw.emplace_back(s, e, minimum, peak_db);
            }
            i = j + 1;
        } else {
            ++i;
        }
    }
    PyBuffer_Release(&view);
    std::vector<std::tuple<int, int, double, double>> merged;
    for (const auto& item : raw) {
        const int s = std::get<0>(item);
        const int e = std::get<1>(item);
        const double minimum = std::get<2>(item);
        const double peak = std::get<3>(item);
        if (!merged.empty() && s - std::get<1>(merged.back()) <= 40) {
            auto& last = merged.back();
            last = std::make_tuple(std::get<0>(last), e, std::min(std::get<2>(last), minimum), std::max(std::get<3>(last), peak));
        } else {
            merged.emplace_back(s, e, minimum, peak);
        }
    }
    PyObject* result = PyList_New(static_cast<Py_ssize_t>(merged.size()));
    if (!result) return nullptr;
    for (size_t k = 0; k < merged.size(); ++k) {
        PyObject* item = Py_BuildValue("(iidd)",
                                       std::get<0>(merged[k]), std::get<1>(merged[k]),
                                       std::get<2>(merged[k]), std::get<3>(merged[k]));
        if (!item) {
            Py_DECREF(result);
            return nullptr;
        }
        PyList_SET_ITEM(result, static_cast<Py_ssize_t>(k), item);
    }
    return result;
}

static PyObject* rms_peak_frames(PyObject* /*self*/, PyObject* args) {
    Py_buffer view;
    Py_ssize_t frame_samples = 0;
    if (!PyArg_ParseTuple(args, "y*n", &view, &frame_samples)) {
        return nullptr;
    }
    if (frame_samples <= 0) {
        PyBuffer_Release(&view);
        PyErr_SetString(PyExc_ValueError, "frame_samples must be positive");
        return nullptr;
    }
    const Py_ssize_t total_samples = view.len / 2;
    const Py_ssize_t count = total_samples / frame_samples;
    std::vector<double> levels(static_cast<size_t>(count));
    std::vector<double> peaks(static_cast<size_t>(count));
    const auto* raw = static_cast<const unsigned char*>(view.buf);
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t f = 0; f < count; ++f) {
        double sum_sq = 0.0;
        double max_abs = 0.0;
        const Py_ssize_t base = f * frame_samples;
        for (Py_ssize_t j = 0; j < frame_samples; ++j) {
            const Py_ssize_t idx = base + j;
            const std::uint16_t lo = raw[idx * 2];
            const std::uint16_t hi = raw[idx * 2 + 1];
            const std::int16_t sample = static_cast<std::int16_t>(lo | (hi << 8));
            const double value = static_cast<double>(sample);
            sum_sq += value * value;
            const double abs_value = std::fabs(value);
            if (abs_value > max_abs) max_abs = abs_value;
        }
        const double rms = std::sqrt(sum_sq / static_cast<double>(frame_samples));
        levels[static_cast<size_t>(f)] = 20.0 * std::log10(std::max(rms, 1.0) / 32768.0);
        peaks[static_cast<size_t>(f)] = std::min(1.0, max_abs / 32768.0);
    }
    Py_END_ALLOW_THREADS
    PyBuffer_Release(&view);
    PyObject* levels_list = PyList_New(count);
    PyObject* peaks_list = PyList_New(count);
    if (!levels_list || !peaks_list) {
        Py_XDECREF(levels_list);
        Py_XDECREF(peaks_list);
        return nullptr;
    }
    for (Py_ssize_t f = 0; f < count; ++f) {
        PyList_SET_ITEM(levels_list, f, PyFloat_FromDouble(levels[static_cast<size_t>(f)]));
        PyList_SET_ITEM(peaks_list, f, PyFloat_FromDouble(peaks[static_cast<size_t>(f)]));
    }
    PyObject* result = PyTuple_Pack(2, levels_list, peaks_list);
    Py_DECREF(levels_list);
    Py_DECREF(peaks_list);
    return result;
}

PyObject* fv_build_waveform_pyramid(PyObject* self, PyObject* args) { return build_waveform_pyramid(self, args); }
PyObject* fv_find_energy_valleys(PyObject* self, PyObject* args) { return find_energy_valleys(self, args); }
PyObject* fv_find_energy_pauses(PyObject* self, PyObject* args) { return find_energy_pauses(self, args); }
PyObject* fv_rms_peak_frames(PyObject* self, PyObject* args) { return rms_peak_frames(self, args); }
