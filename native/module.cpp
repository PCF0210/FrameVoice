#include <Python.h>

#include "native_exports.h"

static PyMethodDef Methods[] = {
    {"rms_peak_frames", fv_rms_peak_frames, METH_VARARGS, "Compute RMS dB and true peak frames from little-endian int16 PCM."},
    {"find_energy_valleys", fv_find_energy_valleys, METH_VARARGS, "Find local energy valleys with sliding-window peak drop."},
    {"build_waveform_pyramid", fv_build_waveform_pyramid, METH_VARARGS, "Build multi-resolution peak/RMS/activity pyramid."},
    {"render_waveform_rgba", fv_render_waveform_rgba, METH_VARARGS, "Render waveform layer into RGBA pixels."},
    {"quality_metrics_batch", fv_quality_metrics_batch, METH_VARARGS, "Batch compute subtitle quality metrics."},
    {nullptr, nullptr, 0, nullptr},
};

static struct PyModuleDef Module = {
    PyModuleDef_HEAD_INIT,
    "framevoice_native",
    "Native C++ acceleration for FrameVoice waveform analysis and subtitle quality metrics.",
    -1,
    Methods,
};

PyMODINIT_FUNC PyInit_framevoice_native(void) {
    PyObject* builder_type = fv_get_waveform_builder_type();
    if (!builder_type) return nullptr;
    PyObject* module = PyModule_Create(&Module);
    if (!module) {
        Py_DECREF(builder_type);
        return nullptr;
    }
    if (PyModule_AddObject(module, "WaveformBuilder", builder_type) < 0) {
        Py_DECREF(builder_type);
        Py_DECREF(module);
        return nullptr;
    }
    return module;
}
