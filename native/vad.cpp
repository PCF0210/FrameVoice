// Silero VAD 原生推理（零第三方依赖，权重来自官方 silero_vad.onnx，MIT License）。
// 网络结构：STFT(卷积实现) -> 4x(Conv1d+ReLU) -> LSTM(128) -> 1x1 Conv -> Sigmoid。
#include <Python.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <vector>

namespace {

struct VadModel {
    bool loaded = false;
    int sample_rate = 0;
    int chunk = 0;
    int ctx = 0;
    int n_fft = 0;
    int hop = 0;
    int bins = 0;
    std::vector<double> stft_basis;  // (2*bins) * n_fft
    std::vector<double> w0, b0;      // [128, bins, 3]
    std::vector<double> w1, b1;      // [64, 128, 3]
    std::vector<double> w2, b2;      // [64, 64, 3]
    std::vector<double> w3, b3;      // [128, 64, 3]
    std::vector<double> w_ih, b_ih;  // [512, 128]
    std::vector<double> w_hh, b_hh;  // [512, 128]
    std::vector<double> w_dec, b_dec;  // [128], [1]
};

VadModel g_model8k;
VadModel g_model16k;

struct Cursor {
    const char* data;
    size_t size;
    size_t pos = 0;

    bool take_u32(uint32_t& out) {
        if (pos + 4 > size) return false;
        std::memcpy(&out, data + pos, 4);
        pos += 4;
        return true;
    }

    bool take_vec(std::vector<double>& out, size_t expect_count) {
        uint32_t n = 0;
        if (!take_u32(n)) return false;
        if (n != expect_count || pos + static_cast<size_t>(n) * 4 > size) return false;
        out.resize(n);
        for (uint32_t i = 0; i < n; ++i) {
            float v = 0.0f;
            std::memcpy(&v, data + pos + static_cast<size_t>(i) * 4, 4);
            out[i] = static_cast<double>(v);
        }
        pos += static_cast<size_t>(n) * 4;
        return true;
    }
};

bool load_one_model(Cursor& cur, VadModel& m, int expected_sr) {
    uint32_t sr = 0, n_tensors = 0;
    if (!cur.take_u32(sr) || !cur.take_u32(n_tensors)) return false;
    if (sr != static_cast<uint32_t>(expected_sr) || n_tensors != 15) return false;

    m.sample_rate = expected_sr;
    m.chunk = expected_sr == 8000 ? 256 : 512;
    m.ctx = expected_sr == 8000 ? 32 : 64;
    m.n_fft = expected_sr == 8000 ? 128 : 256;
    m.hop = expected_sr == 8000 ? 64 : 128;
    m.bins = expected_sr == 8000 ? 65 : 129;

    const int bins = m.bins;
    if (!cur.take_vec(m.stft_basis, static_cast<size_t>(2 * bins) * m.n_fft)) return false;
    if (!cur.take_vec(m.w0, static_cast<size_t>(128) * bins * 3)) return false;
    if (!cur.take_vec(m.b0, 128)) return false;
    if (!cur.take_vec(m.w1, 64 * 128 * 3)) return false;
    if (!cur.take_vec(m.b1, 64)) return false;
    if (!cur.take_vec(m.w2, 64 * 64 * 3)) return false;
    if (!cur.take_vec(m.b2, 64)) return false;
    if (!cur.take_vec(m.w3, 128 * 64 * 3)) return false;
    if (!cur.take_vec(m.b3, 128)) return false;
    if (!cur.take_vec(m.w_ih, 512 * 128)) return false;
    if (!cur.take_vec(m.b_ih, 512)) return false;
    if (!cur.take_vec(m.w_hh, 512 * 128)) return false;
    if (!cur.take_vec(m.b_hh, 512)) return false;
    if (!cur.take_vec(m.w_dec, 128)) return false;
    if (!cur.take_vec(m.b_dec, 1)) return false;
    m.loaded = true;
    return true;
}

inline double sigmoid(double x) {
    if (x >= 0.0) {
        const double e = std::exp(-std::min(80.0, x));
        return 1.0 / (1.0 + e);
    }
    const double e = std::exp(std::max(-80.0, x));
    return e / (1.0 + e);
}

// Conv1d(kernel=3) + ReLU：in 为 [cin][len] 连续布局，out 为 [cout][out_len] 连续布局。
std::vector<double> conv_relu(
    const std::vector<double>& in, int cin, int len,
    const std::vector<double>& w, const std::vector<double>& b, int cout, int stride
) {
    const int out_len = (len - 1) / stride + 1;
    std::vector<double> out(static_cast<size_t>(cout) * out_len, 0.0);
    for (int oc = 0; oc < cout; ++oc) {
        double* orow = &out[static_cast<size_t>(oc) * out_len];
        const double* wrow = &w[static_cast<size_t>(oc) * cin * 3];
        const double bias = b[static_cast<size_t>(oc)];
        for (int o = 0; o < out_len; ++o) {
            double acc = bias;
            for (int ic = 0; ic < cin; ++ic) {
                const double* ip = &in[static_cast<size_t>(ic) * len];
                const double* wp = wrow + ic * 3;
                const int p0 = o * stride - 1;
                for (int kk = 0; kk < 3; ++kk) {
                    const int p = p0 + kk;
                    if (p >= 0 && p < len) acc += wp[kk] * ip[p];
                }
            }
            orow[o] = acc > 0.0 ? acc : 0.0;
        }
    }
    return out;
}

}  // namespace

// silero_vad(pcm_i16_le: bytes, sample_rate: int, weights: bytes) -> (probs_f32_le: bytes, win_ms: int)
PyObject* fv_silero_vad(PyObject* /*self*/, PyObject* args) {
    Py_buffer pcm_view, weight_view;
    int sample_rate = 8000;
    if (!PyArg_ParseTuple(args, "y*iy*", &pcm_view, &sample_rate, &weight_view)) {
        return nullptr;
    }
    if (sample_rate != 8000 && sample_rate != 16000) {
        PyBuffer_Release(&pcm_view);
        PyBuffer_Release(&weight_view);
        PyErr_SetString(PyExc_ValueError, "silero_vad supports only 8000 or 16000 Hz");
        return nullptr;
    }

    VadModel& model = sample_rate == 8000 ? g_model8k : g_model16k;
    if (!model.loaded) {
        // 在持有 GIL 时解析并缓存权重；之后推理阶段只读，无需加锁。
        Cursor cur{static_cast<const char*>(weight_view.buf), static_cast<size_t>(weight_view.len), 0};
        const char* magic = "FVVAD001";
        if (weight_view.len < 12 || std::memcmp(weight_view.buf, magic, 8) != 0) {
            PyBuffer_Release(&pcm_view);
            PyBuffer_Release(&weight_view);
            PyErr_SetString(PyExc_ValueError, "invalid Silero VAD weights header");
            return nullptr;
        }
        cur.pos = 8;
        uint32_t n_models = 0;
        bool ok = cur.take_u32(n_models) && n_models >= 2;
        if (ok) {
            // 文件中按 8k、16k 顺序排列；若模型已缓存其中之一，跳过它直接定位。
            // 简单起见首次按顺序读取至目标模型。
            VadModel tmp8, tmp16;
            if (sample_rate == 8000) {
                ok = load_one_model(cur, model, 8000);
            } else {
                ok = load_one_model(cur, tmp8, 8000) && load_one_model(cur, model, 16000);
                (void)tmp16;
            }
        }
        if (!ok) {
            model.loaded = false;
            PyBuffer_Release(&pcm_view);
            PyBuffer_Release(&weight_view);
            PyErr_SetString(PyExc_ValueError, "invalid Silero VAD weights data");
            return nullptr;
        }
    }
    PyBuffer_Release(&weight_view);

    const Py_ssize_t total = pcm_view.len / static_cast<Py_ssize_t>(sizeof(int16_t));
    std::vector<double> pcm(static_cast<size_t>(total), 0.0);
    if (total > 0) {
        const int16_t* src = static_cast<const int16_t*>(pcm_view.buf);
        for (Py_ssize_t i = 0; i < total; ++i) pcm[static_cast<size_t>(i)] = static_cast<double>(src[i]) / 32768.0;
    }
    PyBuffer_Release(&pcm_view);

    const int chunk = model.chunk;
    const int ctx = model.ctx;
    const int n_fft = model.n_fft;
    const int hop = model.hop;
    const int bins = model.bins;
    const int n_in = chunk + ctx;
    const int l_pad = n_in + ctx;
    const int stft_frames = (l_pad - n_fft) / hop + 1;

    std::vector<double> probs;
    probs.reserve(static_cast<size_t>((total + chunk - 1) / chunk));

    Py_BEGIN_ALLOW_THREADS
    std::vector<double> h(128, 0.0), c(128, 0.0);
    std::vector<double> input_buf(static_cast<size_t>(n_in), 0.0);
    std::vector<double> padded(static_cast<size_t>(l_pad), 0.0);
    std::vector<double> x(128, 0.0), gates(512, 0.0);
    std::vector<double> stft_mag(static_cast<size_t>(bins * stft_frames), 0.0);

    for (Py_ssize_t start = 0; start < total; start += chunk) {
        // 组装 [context, chunk] 输入（尾部不足补零），与官方 wrapper 一致。
        std::fill(input_buf.begin(), input_buf.end(), 0.0);
        const Py_ssize_t ctx_start = start - ctx;
        for (int j = 0; j < ctx; ++j) {
            const Py_ssize_t idx = ctx_start + j;
            if (idx >= 0 && idx < total) input_buf[static_cast<size_t>(j)] = pcm[static_cast<size_t>(idx)];
        }
        for (int j = 0; j < chunk; ++j) {
            const Py_ssize_t idx = start + j;
            if (idx < total) input_buf[static_cast<size_t>(ctx + j)] = pcm[static_cast<size_t>(idx)];
        }
        // reflect 右填充 ctx 个采样点（左填充 0），对应 np.pad(..., mode='reflect')。
        std::memcpy(padded.data(), input_buf.data(), static_cast<size_t>(n_in) * sizeof(double));
        for (int j = 0; j < ctx; ++j) {
            const int ref_idx = n_in - 2 - j;
            padded[static_cast<size_t>(n_in + j)] = ref_idx >= 0 ? input_buf[static_cast<size_t>(ref_idx)] : 0.0;
        }

        // STFT 幅度谱：basis 前 bins 行实部、后 bins 行虚部，取 sqrt(re^2+im^2)。
        for (int f = 0; f < stft_frames; ++f) {
            const double* seg = &padded[static_cast<size_t>(f * hop)];
            for (int k = 0; k < bins; ++k) {
                const double* bre = &model.stft_basis[static_cast<size_t>(k) * n_fft];
                const double* bim = &model.stft_basis[static_cast<size_t>(bins + k) * n_fft];
                double re = 0.0, im = 0.0;
                for (int t = 0; t < n_fft; ++t) {
                    re += bre[t] * seg[t];
                    im += bim[t] * seg[t];
                }
                stft_mag[static_cast<size_t>(k * stft_frames + f)] = std::sqrt(re * re + im * im);
            }
        }

        std::vector<double> e0 = conv_relu(stft_mag, bins, stft_frames, model.w0, model.b0, 128, 1);
        std::vector<double> e1 = conv_relu(e0, 128, stft_frames, model.w1, model.b1, 64, 2);
        // conv1 输出长度 = (stft_frames - 1)/2 + 1
        const int l1 = (stft_frames - 1) / 2 + 1;
        std::vector<double> e2 = conv_relu(e1, 64, l1, model.w2, model.b2, 64, 2);
        const int l2 = (l1 - 1) / 2 + 1;
        std::vector<double> e3 = conv_relu(e2, 64, l2, model.w3, model.b3, 128, 1);

        // encoder.3 输出长度在标准窗口配置下恒为 1，Gather(axis=2, index=0) 取第 0 帧。
        for (int k = 0; k < 128; ++k) x[static_cast<size_t>(k)] = e3[static_cast<size_t>(k)];

        // LSTM：gates = x @ W_ih^T + b_ih + h @ W_hh^T + b_hh，按 i, f, g, o 四门切分。
        for (int i = 0; i < 512; ++i) {
            const double* wi = &model.w_ih[static_cast<size_t>(i) * 128];
            const double* wh = &model.w_hh[static_cast<size_t>(i) * 128];
            double gx = 0.0, gh = 0.0;
            for (int j = 0; j < 128; ++j) {
                gx += wi[j] * x[static_cast<size_t>(j)];
                gh += wh[j] * h[static_cast<size_t>(j)];
            }
            gates[static_cast<size_t>(i)] = (gx + model.b_ih[static_cast<size_t>(i)])
                                          + (gh + model.b_hh[static_cast<size_t>(i)]);
        }
        std::vector<double> h_new(128, 0.0), c_new(128, 0.0);
        for (int k = 0; k < 128; ++k) {
            const double ig = sigmoid(gates[static_cast<size_t>(k)]);
            const double fg = sigmoid(gates[static_cast<size_t>(128 + k)]);
            const double gg = std::tanh(gates[static_cast<size_t>(256 + k)]);
            const double og = sigmoid(gates[static_cast<size_t>(384 + k)]);
            const double cn = fg * c[static_cast<size_t>(k)] + ig * gg;
            c_new[static_cast<size_t>(k)] = cn;
            h_new[static_cast<size_t>(k)] = og * std::tanh(cn);
        }
        h.swap(h_new);
        c.swap(c_new);

        double dec = model.b_dec[0];
        for (int k = 0; k < 128; ++k) {
            const double relu_h = h[static_cast<size_t>(k)] > 0.0 ? h[static_cast<size_t>(k)] : 0.0;
            dec += model.w_dec[static_cast<size_t>(k)] * relu_h;
        }
        probs.push_back(sigmoid(dec));
    }
    Py_END_ALLOW_THREADS

    std::vector<float> probs_f32(probs.size());
    for (size_t i = 0; i < probs.size(); ++i) probs_f32[i] = static_cast<float>(probs[i]);
    PyObject* bytes_obj = PyBytes_FromStringAndSize(
        reinterpret_cast<const char*>(probs_f32.data()),
        static_cast<Py_ssize_t>(probs_f32.size() * sizeof(float))
    );
    if (!bytes_obj) return nullptr;
    return Py_BuildValue("(Ni)", bytes_obj, 32);
}
