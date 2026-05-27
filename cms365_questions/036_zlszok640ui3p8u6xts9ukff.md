# 当 batch size=1 仍 OOM 时，如何结合梯度检查点与微批次累积？

## 解读
国内线上 GPU 资源普遍以 **A100-40G** 或 **V100-32G** 为主，百亿/千亿参数模型即使在 FP16 下也远超单卡显存。面试官想确认两点：  
1. 你是否真正理解 **OOM 的根因**（激活值+参数+临时缓存），而非简单“调小 batch”；  
2. 能否在 **LLMOps 框架** 内把梯度检查点（Activation Checkpointing）与微批次累积（Gradient Accumulation）做成 **可配置、可观测、可回滚** 的闭环，而不是临时 hack。

## 知识点
1. **激活值占比公式**：  
   显存 ≈ 参数 + 梯度 + 优化器状态 + 激活值  
   其中激活值 ∝ (seq_len × hidden_dim × layer_num × batch_size) / checkpoint_segments  
2. **梯度检查点**：以时间换空间，反向时重算激活，理论峰值显存降至 O(√n) 层量级；  
3. **微批次累积**：把全局 batch 拆成 N 个 micro-batch，前向+反向后累加梯度，最后一次性更新，**不改变数学等价性**；  
4. **DeepSpeed ZeRO-3** 与 **Megatron-LM Tensor Parallel** 的显存分配策略，决定 checkpoint 与 accumulation 的插入点；  
5. **PyTorch 2.x torch.compile** 会在图优化阶段自动融合 kernel，可能把 checkpoint 的 offload 计划打乱，需要 **显式标记 no_recompute**；  
6. **LLMOps 监控指标**：  
   - `cuda_memory_reserved_peak`  
   - `checkpoint_recompute_time_ms`  
   - `accumulation_steps`  
   三者必须同时落在 SLO 三角区内，否则触发回滚。

## 答案
分五步落地，全部写成 **config-driven**，方便后续 CI/CD 一键回滚。

1. **显存预算反向推导**  
   先用 `torch.cuda.memory_stats()` 拿到 **A100-40G 实际可用 38.5 GiB**，留出 2 GiB 给 CUDA kernel 碎片，剩余 36.5 GiB。  
   设模型参数量 175B，FP16 下 350 GB，ZeRO-3 切分后每张卡 350 GB / 8 ≈ 43.75 GB，仍超。  
   因此必须 **打开 ZeRO-3 + Tensor Parallel 2-way**，把参数再砍半到 21.9 GB；优化器状态 2×参数 ≈ 43.8 GB，仍超。  
   结论：**必须 offload optimizer states 到 CPU**，此时单卡显存压力只剩激活值。

2. **计算最小 activation 显存**  
   以 2048 seq_len、hidden=12288、80 层为例，原始激活值 ≈ 2 × 2048 × 12288 × 80 × 2 Byte = 7.8 GB。  
   设 checkpoint_segments = 4，显存降至 7.8 GB / 4 ≈ 1.95 GB，**满足 < 36.5 GB - 21.9 GB = 14.6 GB 安全区**。

3. **插入梯度检查点**  
   在 **Megatron-LM** 的 `pre_hook` 里对每 `model.transformer.layers[i]` 包一层  
   ```
   checkpoint_sequential(..., segments=cfg.checkpoint_segments)
   ```
   同时给 `torch.utils.checkpoint` 传 `use_reentrant=False`，避免 **PyTorch 2.x 图断点**导致两次 D2H 拷贝。

4. **配置微批次累积**  
   全局 batch=128，卡数=8，micro-batch=1，则 accumulation_steps = 128 / 8 / 1 = 16。  
   在 **DeepSpeed JSON** 里写死  
   ```
   "gradient_accumulation_steps": 16,
   "train_micro_batch_size_per_gpu": 1
   ```
   并在 `deepspeed.initialize()` 之前用 `torch.cuda.empty_cache()` 清碎片，防止 **NCCL AllReduce 临时 buffer** 叠加。

5. **LLMOps 观测与熔断**  
   每 10 step 上报 `cuda_memory_reserved_peak` 到 Prometheus；若 > 37 GiB，立即触发 **checkpoint_segments *= 2** 并热重启，**无需重新排队调度**。  
   同时把 `accumulation_steps` 自动翻倍，保证全局 batch 不变，**训练曲线平滑**。

一句话总结：  
**“在 ZeRO-3+TP 把参数和优化器状态压到 CPU 后，用 checkpoint_segments 控制激活值，再用 accumulation_steps 把全局 batch 拆成单卡 micro-batch=1，显存与吞吐同时可观测、可回滚。”**

## 拓展思考
1. **异构内存池**：国内不少云厂商已上线 **A100-80G + 200 GB/s NVLink + 1 TB CXL 内存扩展**，可把 checkpoint 的 CPU offload 换成 **CXL-memory offload**，延迟从 8 ms 降到 2 ms，accumulation_steps 可降到 4，训练提速 1.7×。  
2. **序列并行（SP）**：当 seq_len=4096 时，激活值再次翻倍，可引入 **Megatron-SP** 把序列维度切到 4 路，配合 checkpoint_segments=8，显存再降 50%，但通信量 +20%，需在 **LLMOps 里新增 `sequence_parallel_size` 作为弹性维度**。  
3. **自动调优服务**：基于 **贝叶斯搜索** 在 20 分钟内穷举 `{checkpoint_segments, accumulation_steps, tp_size, sp_size}` 四维空间，找到 **Pareto 前沿**，输出一条 **“显存-吞吐-收敛” 三目标最优曲线**，后续新模型直接复用，**把人工调参时间从 2 天压缩到 30 分钟**，这是国内大厂 LLMOps 平台的核心竞争力之一。
