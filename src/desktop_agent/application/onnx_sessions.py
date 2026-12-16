"""Configure ONNX sessions used by the local grounding adapters."""


def session_options(cpu_threads: int):
    import onnxruntime as ort

    if cpu_threads < 1:
        raise ValueError("cpu_threads must be positive")
    options = ort.SessionOptions()
    options.intra_op_num_threads = cpu_threads
    options.inter_op_num_threads = 1
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return options
