#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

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

static PyMethodDef Methods[] = {
    {"rms_peak_frames", rms_peak_frames, METH_VARARGS, "Compute RMS dB and true peak frames from little-endian int16 PCM."},
    {"find_energy_valleys", find_energy_valleys, METH_VARARGS, "Find local energy valleys with sliding-window peak drop."},
    {nullptr, nullptr, 0, nullptr},
};

static struct PyModuleDef Module = {
    PyModuleDef_HEAD_INIT,
    "framevoice_native",
    "Native C++ acceleration for FrameVoice waveform analysis.",
    -1,
    Methods,
};

PyMODINIT_FUNC PyInit_framevoice_native(void) {
    return PyModule_Create(&Module);
}
