#include <Python.h>
#include <cmath>
#include <cstdint>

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

PyObject* fv_quality_metrics_batch(PyObject* self, PyObject* args) { return quality_metrics_batch(self, args); }
