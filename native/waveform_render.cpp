#include <Python.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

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

PyObject* fv_render_waveform_rgba(PyObject* self, PyObject* args) { return render_waveform_rgba(self, args); }
