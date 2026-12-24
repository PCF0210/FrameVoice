#pragma once

#include <Python.h>

PyObject* fv_rms_peak_frames(PyObject* self, PyObject* args);
PyObject* fv_find_energy_valleys(PyObject* self, PyObject* args);
PyObject* fv_find_energy_pauses(PyObject* self, PyObject* args);
PyObject* fv_build_waveform_pyramid(PyObject* self, PyObject* args);
PyObject* fv_render_waveform_rgba(PyObject* self, PyObject* args);
PyObject* fv_quality_metrics_batch(PyObject* self, PyObject* args);
PyObject* fv_timeline_build_candidates(PyObject* self, PyObject* args);
PyObject* fv_timeline_match_pauses(PyObject* self, PyObject* args);
PyObject* fv_timeline_reconstruct(PyObject* self, PyObject* args);
PyObject* fv_align_words_cues(PyObject* self, PyObject* args);
PyObject* fv_analyze_acoustic(PyObject* self, PyObject* args);
PyObject* fv_silero_vad(PyObject* self, PyObject* args);
PyObject* fv_get_waveform_builder_type(void);
PyObject* fv_create_search_index_type(void);
PyObject* fv_search_texts(PyObject* self, PyObject* args);
