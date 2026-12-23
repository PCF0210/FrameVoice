#include <Python.h>

#include <algorithm>
#include <cstdint>
#include <new>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace {

using CodeString = std::basic_string<Py_UCS4>;
using PostingMap = std::unordered_map<Py_UCS4, std::unordered_set<std::uint32_t>>;

struct SearchIndexObject {
    PyObject_HEAD
    std::vector<CodeString>* documents;
    PostingMap* postings;
};

bool read_unicode(PyObject* obj, CodeString& output) {
    if (!PyUnicode_Check(obj)) {
        PyErr_SetString(PyExc_TypeError, "subtitle text must be str");
        return false;
    }
    const Py_ssize_t length = PyUnicode_GetLength(obj);
    if (length < 0) return false;
    Py_UCS4* buffer = PyUnicode_AsUCS4Copy(obj);
    if (!buffer) return false;
    try {
        output.assign(buffer, buffer + length);
    } catch (const std::bad_alloc&) {
        PyMem_Free(buffer);
        PyErr_NoMemory();
        return false;
    }
    PyMem_Free(buffer);
    return true;
}

void remove_document(PostingMap& postings, std::uint32_t row, const CodeString& text) {
    std::unordered_set<Py_UCS4> seen;
    for (Py_UCS4 ch : text) {
        if (!seen.insert(ch).second) continue;
        auto it = postings.find(ch);
        if (it == postings.end()) continue;
        it->second.erase(row);
        if (it->second.empty()) postings.erase(it);
    }
}

void add_document(PostingMap& postings, std::uint32_t row, const CodeString& text) {
    for (Py_UCS4 ch : text) postings[ch].insert(row);
}

PyObject* make_index_object(PyTypeObject* type, PyObject* /*args*/, PyObject* /*kwargs*/) {
    auto* self = reinterpret_cast<SearchIndexObject*>(type->tp_alloc(type, 0));
    if (!self) return nullptr;
    self->documents = new (std::nothrow) std::vector<CodeString>();
    self->postings = new (std::nothrow) PostingMap();
    if (!self->documents || !self->postings) {
        delete self->documents;
        delete self->postings;
        self->documents = nullptr;
        self->postings = nullptr;
        Py_DECREF(self);
        return PyErr_NoMemory();
    }
    return reinterpret_cast<PyObject*>(self);
}

void search_index_dealloc(SearchIndexObject* self) {
    delete self->postings;
    delete self->documents;
    self->postings = nullptr;
    self->documents = nullptr;
    Py_TYPE(self)->tp_free(reinterpret_cast<PyObject*>(self));
}

PyObject* search_index_set_texts(PyObject* self_obj, PyObject* args) {
    PyObject* texts_obj = nullptr;
    if (!PyArg_ParseTuple(args, "O", &texts_obj)) return nullptr;
    if (!PyList_Check(texts_obj)) {
        PyErr_SetString(PyExc_TypeError, "texts must be a list of str");
        return nullptr;
    }
    auto* self = reinterpret_cast<SearchIndexObject*>(self_obj);
    const Py_ssize_t count = PyList_GET_SIZE(texts_obj);
    try {
        std::vector<CodeString> documents;
        documents.reserve(static_cast<std::size_t>(count));
        PostingMap postings;
        for (Py_ssize_t row = 0; row < count; ++row) {
            CodeString text;
            if (!read_unicode(PyList_GET_ITEM(texts_obj, row), text)) return nullptr;
            add_document(postings, static_cast<std::uint32_t>(row), text);
            documents.push_back(std::move(text));
        }
        self->documents->swap(documents);
        self->postings->swap(postings);
    } catch (const std::bad_alloc&) {
        return PyErr_NoMemory();
    }
    Py_RETURN_NONE;
}

PyObject* search_index_update_text(PyObject* self_obj, PyObject* args) {
    Py_ssize_t index = 0;
    PyObject* text_obj = nullptr;
    if (!PyArg_ParseTuple(args, "nO", &index, &text_obj)) return nullptr;
    auto* self = reinterpret_cast<SearchIndexObject*>(self_obj);
    if (index < 0 || static_cast<std::size_t>(index) >= self->documents->size()) {
        PyErr_SetString(PyExc_IndexError, "search index row out of range");
        return nullptr;
    }
    CodeString text;
    if (!read_unicode(text_obj, text)) return nullptr;
    try {
        const auto row = static_cast<std::uint32_t>(index);
        remove_document(*self->postings, row, (*self->documents)[static_cast<std::size_t>(index)]);
        add_document(*self->postings, row, text);
        (*self->documents)[static_cast<std::size_t>(index)] = std::move(text);
    } catch (const std::bad_alloc&) {
        return PyErr_NoMemory();
    }
    Py_RETURN_NONE;
}

PyObject* search_index_search(PyObject* self_obj, PyObject* args) {
    PyObject* needle_obj = nullptr;
    if (!PyArg_ParseTuple(args, "O", &needle_obj)) return nullptr;
    auto* self = reinterpret_cast<SearchIndexObject*>(self_obj);
    CodeString needle;
    if (!read_unicode(needle_obj, needle)) return nullptr;
    const Py_ssize_t count = static_cast<Py_ssize_t>(self->documents->size());
    try {
        std::vector<Py_ssize_t> matches;
        if (needle.empty()) {
            matches.reserve(static_cast<std::size_t>(count));
            for (Py_ssize_t row = 0; row < count; ++row) matches.push_back(row);
        } else {
            const std::unordered_set<std::uint32_t>* candidates = nullptr;
            std::unordered_set<Py_UCS4> checked;
            for (Py_UCS4 ch : needle) {
                if (!checked.insert(ch).second) continue;
                auto it = self->postings->find(ch);
                if (it == self->postings->end()) return PyList_New(0);
                if (candidates == nullptr || it->second.size() < candidates->size()) {
                    candidates = &it->second;
                }
            }
            if (candidates == nullptr) return PyList_New(0);
            matches.reserve(candidates->size());
            for (std::uint32_t row : *candidates) {
                const CodeString& text = (*self->documents)[row];
                if (text.find(needle) != CodeString::npos) matches.push_back(static_cast<Py_ssize_t>(row));
            }
            std::sort(matches.begin(), matches.end());
        }
        PyObject* result = PyList_New(static_cast<Py_ssize_t>(matches.size()));
        if (!result) return nullptr;
        for (std::size_t i = 0; i < matches.size(); ++i) {
            PyObject* value = PyLong_FromSsize_t(matches[i]);
            if (!value) {
                Py_DECREF(result);
                return nullptr;
            }
            PyList_SET_ITEM(result, static_cast<Py_ssize_t>(i), value);
        }
        return result;
    } catch (const std::bad_alloc&) {
        return PyErr_NoMemory();
    }
}

PyObject* search_index_clear(PyObject* self_obj, PyObject* /*args*/) {
    auto* self = reinterpret_cast<SearchIndexObject*>(self_obj);
    self->documents->clear();
    self->postings->clear();
    Py_RETURN_NONE;
}

PyObject* search_index_count(PyObject* self_obj, void* /*closure*/) {
    auto* self = reinterpret_cast<SearchIndexObject*>(self_obj);
    return PyLong_FromSize_t(self->documents->size());
}

PyMethodDef SearchIndexMethods[] = {
    {"set_texts", search_index_set_texts, METH_VARARGS, "Replace indexed texts and rebuild postings."},
    {"update_text", search_index_update_text, METH_VARARGS, "Incrementally update one indexed row."},
    {"search", search_index_search, METH_VARARGS, "Return sorted row indices containing the query."},
    {"clear", search_index_clear, METH_NOARGS, "Remove all indexed texts."},
    {nullptr, nullptr, 0, nullptr},
};

PyGetSetDef SearchIndexGetSet[] = {
    {"count", search_index_count, nullptr, "Number of indexed subtitle texts.", nullptr},
    {nullptr, nullptr, nullptr, nullptr, nullptr},
};

PyTypeObject SearchIndexType = {
    PyVarObject_HEAD_INIT(nullptr, 0)
};

PyObject* search_texts_compat(PyObject* /*self*/, PyObject* args) {
    PyObject* texts_obj = nullptr;
    PyObject* needle_obj = nullptr;
    int case_sensitive = 0;
    if (!PyArg_ParseTuple(args, "OO|p", &texts_obj, &needle_obj, &case_sensitive)) return nullptr;
    if (!PyList_Check(texts_obj) || !PyUnicode_Check(needle_obj)) {
        PyErr_SetString(PyExc_TypeError, "texts must be list and needle must be str");
        return nullptr;
    }
    try {
        CodeString needle;
        if (!read_unicode(needle_obj, needle)) return nullptr;
        if (!case_sensitive) {
            for (Py_UCS4& ch : needle) {
                if (ch >= 'A' && ch <= 'Z') ch += ('a' - 'A');
            }
        }
        PyObject* result = PyList_New(0);
        if (!result) return nullptr;
        const Py_ssize_t count = PyList_GET_SIZE(texts_obj);
        if (needle.empty()) {
            for (Py_ssize_t row = 0; row < count; ++row) {
                PyObject* value = PyLong_FromSsize_t(row);
                if (!value || PyList_Append(result, value) < 0) {
                    Py_XDECREF(value);
                    Py_DECREF(result);
                    return nullptr;
                }
                Py_DECREF(value);
            }
            return result;
        }
        for (Py_ssize_t row = 0; row < count; ++row) {
            CodeString text;
            if (!read_unicode(PyList_GET_ITEM(texts_obj, row), text)) {
                Py_DECREF(result);
                return nullptr;
            }
            bool found = false;
            for (std::size_t start = 0; start + needle.size() <= text.size() && !found; ++start) {
                bool equal = true;
                for (std::size_t j = 0; j < needle.size(); ++j) {
                    Py_UCS4 ch = text[start + j];
                    if (!case_sensitive && ch >= 'A' && ch <= 'Z') ch += ('a' - 'A');
                    if (ch != needle[j]) {
                        equal = false;
                        break;
                    }
                }
                found = equal;
            }
            if (found) {
                PyObject* value = PyLong_FromSsize_t(row);
                if (!value || PyList_Append(result, value) < 0) {
                    Py_XDECREF(value);
                    Py_DECREF(result);
                    return nullptr;
                }
                Py_DECREF(value);
            }
        }
        return result;
    } catch (const std::bad_alloc&) {
        return PyErr_NoMemory();
    }
}

}  // namespace

PyObject* fv_create_search_index_type() {
    SearchIndexType.tp_name = "framevoice_native.SearchIndex";
    SearchIndexType.tp_basicsize = sizeof(SearchIndexObject);
    SearchIndexType.tp_itemsize = 0;
    SearchIndexType.tp_dealloc = reinterpret_cast<destructor>(search_index_dealloc);
    SearchIndexType.tp_flags = Py_TPFLAGS_DEFAULT;
    SearchIndexType.tp_doc = "Incremental Unicode substring index for subtitle rows.";
    SearchIndexType.tp_methods = SearchIndexMethods;
    SearchIndexType.tp_getset = SearchIndexGetSet;
    SearchIndexType.tp_new = make_index_object;
    if (PyType_Ready(&SearchIndexType) < 0) return nullptr;
    Py_INCREF(&SearchIndexType);
    return reinterpret_cast<PyObject*>(&SearchIndexType);
}

PyObject* fv_search_texts(PyObject* self, PyObject* args) { return search_texts_compat(self, args); }
