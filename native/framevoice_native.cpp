#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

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
