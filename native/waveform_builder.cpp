#include <Python.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

#include "native_util.h"

typedef struct {
    PyObject_HEAD
    int frame_samples;
    std::vector<std::uint8_t>* pending;
    std::vector<double>* db;
    std::vector<double>* peaks;
} WaveformBuilderObject;

static void builder_dealloc(WaveformBuilderObject* self) {
    delete self->pending; delete self->db; delete self->peaks;
    Py_TYPE(self)->tp_free(reinterpret_cast<PyObject*>(self));
}

static PyObject* builder_new(PyTypeObject* type, PyObject*, PyObject*) {
    auto* self = reinterpret_cast<WaveformBuilderObject*>(type->tp_alloc(type, 0));
    if (!self) return nullptr;
    self->pending = new std::vector<std::uint8_t>();
    self->db = new std::vector<double>();
    self->peaks = new std::vector<double>();
    self->frame_samples = 160;
    return reinterpret_cast<PyObject*>(self);
}

static int builder_init(WaveformBuilderObject* self, PyObject* args, PyObject*) {
    int frame_samples = 160;
    if (!PyArg_ParseTuple(args, "|i", &frame_samples)) return -1;
    if (frame_samples <= 0) { PyErr_SetString(PyExc_ValueError, "frame_samples must be positive"); return -1; }
    self->frame_samples = frame_samples;
    return 0;
}

static PyObject* builder_feed(WaveformBuilderObject* self, PyObject* args) {
    Py_buffer view;
    if (!PyArg_ParseTuple(args, "y*", &view)) return nullptr;
    const auto* data = static_cast<const std::uint8_t*>(view.buf);
    self->pending->insert(self->pending->end(), data, data + view.len);
    PyBuffer_Release(&view);
    const size_t frame_bytes = static_cast<size_t>(self->frame_samples) * 2;
    const size_t count = self->pending->size() / frame_bytes;
    Py_BEGIN_ALLOW_THREADS
    for (size_t f = 0; f < count; ++f) {
        double sum_sq = 0.0, max_abs = 0.0;
        const size_t base = f * frame_bytes;
        for (int j = 0; j < self->frame_samples; ++j) {
            const size_t idx = base + static_cast<size_t>(j) * 2;
            const std::uint16_t lo = (*self->pending)[idx];
            const std::uint16_t hi = (*self->pending)[idx + 1];
            const std::int16_t sample = static_cast<std::int16_t>(lo | (hi << 8));
            const double value = static_cast<double>(sample);
            sum_sq += value * value;
            max_abs = std::max(max_abs, std::fabs(value));
        }
        const double rms = std::sqrt(sum_sq / self->frame_samples);
        self->db->push_back(20.0 * std::log10(std::max(rms, 1.0) / 32768.0));
        self->peaks->push_back(std::min(1.0, max_abs / 32768.0));
    }
    Py_END_ALLOW_THREADS
    if (count > 0) self->pending->erase(self->pending->begin(), self->pending->begin() + count * frame_bytes);
    return PyLong_FromSize_t(count);
}

static PyObject* builder_finish(WaveformBuilderObject* self, PyObject*) {
    const size_t n = self->db->size();
    std::vector<float> db32(n), peak32(n);
    double peak_db = -120.0;
    for (size_t i = 0; i < n; ++i) {
        db32[i] = static_cast<float>((*self->db)[i]);
        peak32[i] = static_cast<float>((*self->peaks)[i]);
        if ((*self->db)[i] > peak_db) peak_db = (*self->db)[i];
    }
    const double threshold = std::max(-60.0, peak_db - 38.0);
    std::vector<std::uint8_t> active((n + 7) / 8, 0);
    for (size_t i = 0; i < n; ++i) if ((*self->db)[i] >= threshold) active[i / 8] |= static_cast<std::uint8_t>(1u << (i % 8));
    PyObject* db_bytes = bytes_from_floats(db32);
    PyObject* peak_bytes = bytes_from_floats(peak32);
    PyObject* active_bytes = PyBytes_FromStringAndSize(reinterpret_cast<const char*>(active.data()), static_cast<Py_ssize_t>(active.size()));
    PyObject* result = Py_BuildValue("(NNNK)", db_bytes, peak_bytes, active_bytes, static_cast<unsigned long long>(n));
    return result;
}

static PyMethodDef BuilderMethods[] = {
    {"feed", reinterpret_cast<PyCFunction>(builder_feed), METH_VARARGS, "Feed PCM bytes."},
    {"finish", reinterpret_cast<PyCFunction>(builder_finish), METH_NOARGS, "Finish and return packed float32 stats plus active bitset."},
    {nullptr, nullptr, 0, nullptr},
};

static PyTypeObject WaveformBuilderType = { PyVarObject_HEAD_INIT(nullptr, 0) };

PyObject* fv_get_waveform_builder_type(void) {
    static bool ready = false;
    if (!ready) {
        WaveformBuilderType.tp_name = "framevoice_native.WaveformBuilder";
        WaveformBuilderType.tp_basicsize = sizeof(WaveformBuilderObject);
        WaveformBuilderType.tp_dealloc = reinterpret_cast<destructor>(builder_dealloc);
        WaveformBuilderType.tp_flags = Py_TPFLAGS_DEFAULT;
        WaveformBuilderType.tp_doc = "Streaming PCM RMS/peak accumulator.";
        WaveformBuilderType.tp_methods = BuilderMethods;
        WaveformBuilderType.tp_init = reinterpret_cast<initproc>(builder_init);
        WaveformBuilderType.tp_new = builder_new;
        if (PyType_Ready(&WaveformBuilderType) < 0) return nullptr;
        ready = true;
    }
    Py_INCREF(&WaveformBuilderType);
    return reinterpret_cast<PyObject*>(&WaveformBuilderType);
}
