#pragma once

#include <Python.h>
#include <vector>

static inline PyObject* bytes_from_floats(const std::vector<float>& values) {
    return PyBytes_FromStringAndSize(
        reinterpret_cast<const char*>(values.data()),
        static_cast<Py_ssize_t>(values.size() * sizeof(float))
    );
}
