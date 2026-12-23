#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <vector>

static PyObject* bytes_from_floats(const std::vector<float>& values) {
    return PyBytes_FromStringAndSize(
        reinterpret_cast<const char*>(values.data()),
        static_cast<Py_ssize_t>(values.size() * sizeof(float))
    );
}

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

static inline void set_rgba(std::vector<std::uint8_t>& data, int width, int height, int x, int y, int r, int g, int b) {
    if (x < 0 || x >= width || y < 0 || y >= height) return;
    const size_t idx = (static_cast<size_t>(y) * width + x) * 4;
    data[idx] = static_cast<std::uint8_t>(r);
    data[idx + 1] = static_cast<std::uint8_t>(g);
    data[idx + 2] = static_cast<std::uint8_t>(b);
    data[idx + 3] = 255;
}

static PyObject* render_waveform_rgba(PyObject* /*self*/, PyObject* args) {
    Py_buffer peaks_view, rms_view, active_view;
    int frame_ms, view_start, view_end, width, height;
    if (!PyArg_ParseTuple(args, "y*y*y*iiiii", &peaks_view, &rms_view, &active_view, &frame_ms, &view_start, &view_end, &width, &height)) return nullptr;
    const Py_ssize_t n = peaks_view.len / static_cast<Py_ssize_t>(sizeof(float));
    if (frame_ms <= 0 || width <= 0 || height <= 0 || n <= 0 ||
        rms_view.len / static_cast<Py_ssize_t>(sizeof(float)) != n || active_view.len != n) {
        PyBuffer_Release(&peaks_view); PyBuffer_Release(&rms_view); PyBuffer_Release(&active_view);
        PyErr_SetString(PyExc_ValueError, "invalid waveform render arguments");
        return nullptr;
    }
    const auto* peaks = static_cast<const float*>(peaks_view.buf);
    const auto* rms = static_cast<const float*>(rms_view.buf);
    const auto* active = static_cast<const std::uint8_t*>(active_view.buf);
    std::vector<std::uint8_t> output(static_cast<size_t>(width) * height * 4, 0);
    const double left = 10.0;
    const double right = std::max(11.0, static_cast<double>(width) - 10.0);
    const double span = std::max(1, view_end - view_start);
    const double center = 37.0, half = 27.0;
    const double ms_per_px = span / std::max(1.0, right - left);
    Py_BEGIN_ALLOW_THREADS
    for (int px = static_cast<int>(left); px <= static_cast<int>(right) && px < width; ++px) {
        const double ms = view_start + (px - left) / std::max(1.0, right - left) * span;
        if (ms < 0) continue;
        const Py_ssize_t f0 = std::max<Py_ssize_t>(0, static_cast<Py_ssize_t>(ms / frame_ms));
        const Py_ssize_t f1 = std::min<Py_ssize_t>(n, std::max<Py_ssize_t>(f0 + 1, static_cast<Py_ssize_t>((ms + ms_per_px) / frame_ms) + 1));
        if (f0 >= n) break;
        float amp = 0.0f, rms_amp = 0.0f;
        bool is_active = false;
        for (Py_ssize_t f = f0; f < f1; ++f) {
            amp = std::max(amp, peaks[f]);
            rms_amp = std::max(rms_amp, rms[f]);
            is_active = is_active || (active[f] != 0);
        }
        if (is_active) {
            for (int y = static_cast<int>(center - half); y < static_cast<int>(center + half); ++y)
                set_rgba(output, width, height, px, y, 15, 42, 35);
        }
        if (amp > 0.008f) {
            const int peak_h = std::max(1, static_cast<int>(std::lround(amp * half)));
            for (int y = static_cast<int>(std::lround(center - peak_h)); y <= static_cast<int>(std::lround(center + peak_h)); ++y)
                set_rgba(output, width, height, px, y, 58, 146, 120);
            const double r_h = std::max(0.0, std::min<double>(amp, rms_amp) * half);
            if (r_h > 0.5) {
                for (int y = static_cast<int>(std::lround(center - r_h)); y <= static_cast<int>(std::lround(center + r_h)); ++y)
                    set_rgba(output, width, height, px, y, 140, 233, 203);
            }
        }
    }
    Py_END_ALLOW_THREADS
    PyBuffer_Release(&peaks_view); PyBuffer_Release(&rms_view); PyBuffer_Release(&active_view);
    return PyBytes_FromStringAndSize(reinterpret_cast<const char*>(output.data()), static_cast<Py_ssize_t>(output.size()));
}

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

static double char_width_cpp(Py_UCS4 ch) {
    if (ch == '\t') return 0.5;
    if ((ch >= 0x0300 && ch <= 0x036F) || (ch >= 0x1AB0 && ch <= 0x1AFF) || (ch >= 0x20D0 && ch <= 0x20FF) || (ch >= 0xFE20 && ch <= 0xFE2F)) return 0.0;
    if (ch == ' ') return 0.32;
    if ((ch >= 0x3000 && ch <= 0x303F) || (ch >= 0x3040 && ch <= 0x30FF) || (ch >= 0x3400 && ch <= 0x9FFF) || (ch >= 0xAC00 && ch <= 0xD7AF) || (ch >= 0xF900 && ch <= 0xFAFF) || (ch >= 0xFF00 && ch <= 0xFFEF)) return 1.0;
    if (ch < 128) return ((ch >= '0' && ch <= '9') || (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z')) ? 0.55 : 0.35;
    if (ch <= 0x024F && ((ch >= 0x00C0 && ch <= 0x024F) && ch != 0x00D7 && ch != 0x00F7)) return 0.55;
    return 0.4;
}

static PyObject* quality_metrics_batch(PyObject* /*self*/, PyObject* args) {
    PyObject* texts_obj; Py_buffer starts_view, ends_view, prev_view;
    int max_line_chars, max_lines, min_ms, max_ms; double max_speed;
    if (!PyArg_ParseTuple(args, "Oy*y*y*iiiid", &texts_obj, &starts_view, &ends_view, &prev_view, &max_line_chars, &max_lines, &min_ms, &max_ms, &max_speed)) return nullptr;
    if (!PyList_Check(texts_obj)) { PyErr_SetString(PyExc_TypeError, "texts must be list"); return nullptr; }
    const Py_ssize_t n = PyList_GET_SIZE(texts_obj);
    if (starts_view.len / static_cast<Py_ssize_t>(sizeof(std::int64_t)) != n || ends_view.len / static_cast<Py_ssize_t>(sizeof(std::int64_t)) != n || prev_view.len / static_cast<Py_ssize_t>(sizeof(std::int64_t)) != n) {
        PyBuffer_Release(&starts_view); PyBuffer_Release(&ends_view); PyBuffer_Release(&prev_view);
        PyErr_SetString(PyExc_ValueError, "quality metric array length mismatch"); return nullptr;
    }
    const auto* starts = static_cast<const std::int64_t*>(starts_view.buf);
    const auto* ends = static_cast<const std::int64_t*>(ends_view.buf);
    const auto* prevs = static_cast<const std::int64_t*>(prev_view.buf);
    PyObject* result = PyList_New(n);
    for (Py_ssize_t i = 0; i < n && result; ++i) {
        PyObject* text_obj = PyList_GET_ITEM(texts_obj, i);
        if (!PyUnicode_Check(text_obj)) { Py_DECREF(result); result = nullptr; PyErr_SetString(PyExc_TypeError, "text must be str"); break; }
        const Py_ssize_t len = PyUnicode_GET_LENGTH(text_obj);
        const int kind = PyUnicode_KIND(text_obj);
        const void* data = PyUnicode_DATA(text_obj);
        const int duration = static_cast<int>(ends[i] - starts[i]);
        int flags = 0;
        if (starts[i] < 0 || duration <= 0) flags |= 1;
        if (prevs[i] >= 0 && starts[i] < prevs[i]) flags |= 2;
        bool nonspace = false; double cjk = 0, latin = 0; int line_no = 1, max_width_i = 0, first_punct = 0, wide_line = 0; double wide_width = 0;
        double line_width = 0;
        for (Py_ssize_t j = 0; j < len; ++j) {
            const Py_UCS4 ch = PyUnicode_READ(kind, data, j);
            if (ch == '\n') {
                int w = static_cast<int>(std::lround(line_width));
                if (w > max_width_i) max_width_i = w;
                if (wide_line == 0 && line_width > max_line_chars + 1e-9) { wide_line = line_no; wide_width = line_width; }
                line_no += 1; line_width = 0; continue;
            }
            if (ch == ' ' || ch == '\t' || ch == '\r' || ch == '\f' || ch == '\v') continue;
            nonspace = true;
            if (j == 0 || PyUnicode_READ(kind, data, j - 1) == '\n') {
                if (first_punct == 0 && (ch == 0xFF0C || ch == 0x3002 || ch == 0xFF01 || ch == 0xFF1F || ch == 0xFF1B || ch == 0xFF1A || ch == 0x3001 || ch == ',' || ch == '.' || ch == '!' || ch == '?' || ch == ';' || ch == ':')) first_punct = line_no;
            }
            line_width += char_width_cpp(ch);
            if ((ch >= '0' && ch <= '9') || (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z')) latin += 1;
            else if ((ch >= 0x3400 && ch <= 0x9FFF) || (ch >= 0x3040 && ch <= 0x30FF) || (ch >= 0xAC00 && ch <= 0xD7AF)) cjk += 1;
        }
        int w = static_cast<int>(std::lround(line_width));
        if (w > max_width_i) max_width_i = w;
        if (wide_line == 0 && line_width > max_line_chars + 1e-9) { wide_line = line_no; wide_width = line_width; }
        if (!nonspace) flags |= 4;
        else if (duration > 0) {
            if (duration < min_ms) flags |= 8;
            if (duration > max_ms) flags |= 16;
            const double units = cjk + latin * 0.5;
            if (units > 0 && units / (duration / 1000.0) > max_speed + 1e-9) flags |= 32;
        }
        if (line_no > max_lines) flags |= 64;
        if (wide_line) flags |= 128;
        if (first_punct) flags |= 256;
        PyObject* item = Py_BuildValue("(iiddiii)", flags, duration, cjk + latin * 0.5, wide_width, line_no, first_punct, wide_line);
        if (!item) { Py_DECREF(result); result = nullptr; break; }
        PyList_SET_ITEM(result, i, item);
    }
    PyBuffer_Release(&starts_view); PyBuffer_Release(&ends_view); PyBuffer_Release(&prev_view);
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
    {"build_waveform_pyramid", build_waveform_pyramid, METH_VARARGS, "Build multi-resolution peak/RMS/activity pyramid."},
    {"render_waveform_rgba", render_waveform_rgba, METH_VARARGS, "Render waveform layer into RGBA pixels."},
    {"quality_metrics_batch", quality_metrics_batch, METH_VARARGS, "Batch compute subtitle quality metrics."},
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
    WaveformBuilderType.tp_name = "framevoice_native.WaveformBuilder";
    WaveformBuilderType.tp_basicsize = sizeof(WaveformBuilderObject);
    WaveformBuilderType.tp_dealloc = reinterpret_cast<destructor>(builder_dealloc);
    WaveformBuilderType.tp_flags = Py_TPFLAGS_DEFAULT;
    WaveformBuilderType.tp_doc = "Streaming PCM RMS/peak accumulator.";
    WaveformBuilderType.tp_methods = BuilderMethods;
    WaveformBuilderType.tp_init = reinterpret_cast<initproc>(builder_init);
    WaveformBuilderType.tp_new = builder_new;
    if (PyType_Ready(&WaveformBuilderType) < 0) return nullptr;
    PyObject* module = PyModule_Create(&Module);
    if (!module) return nullptr;
    Py_INCREF(&WaveformBuilderType);
    if (PyModule_AddObject(module, "WaveformBuilder", reinterpret_cast<PyObject*>(&WaveformBuilderType)) < 0) {
        Py_DECREF(&WaveformBuilderType);
        Py_DECREF(module);
        return nullptr;
    }
    return module;
}
