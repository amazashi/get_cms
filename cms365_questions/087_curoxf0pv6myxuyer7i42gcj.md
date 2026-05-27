# 如何基于 profiling 结果自动调整 micro-batch 数并减少气泡？

## 解读
在国内互联网大厂的 GPU 集群里，**气泡（bubble）** 指的是流水线并行中某些卡空等、无计算的空隙。面试官真正想考察的是：  
1. 你能否把 profiling 数据（**GPU 利用率、SM 占用、PCIe/NVLink 传输耗时、kernel 排队时长**）翻译成“气泡率”指标；  
2. 能否用算法自动算出最优 **micro-batch 数（m）**，使得 **bubble_time / total_time** 最小，同时不炸显存；  
3. 能否在 **LLMOps 流水线** 里闭环：监控→决策→热更新→回滚，全程无人值守。  

## 知识点
1. 气泡率公式  
   **bubble_ratio = (p – 1) × (f + b) / [m × (f + b) + (p – 1) × (f + b)] = (p – 1) / (m + p – 1)**  
   其中 p=stage 数，f=前向时间，b=后向时间，m=micro-batch 数。  
2. 显存模型  
   **peak_memory = model_state + activation + pipeline_buffer + optimizer_state**  
   其中 **pipeline_buffer ∝ m × per_micro_batch_activation**；m 增大 1 倍，buffer 近似增大 1 倍。  
3. 自动调参算法  
   国内落地常用 **“二分 + 贪心”** 双阶段：  
   - 阶段一：在“显存红线”内用二分法找最大可行 m；  
   - 阶段二：以气泡率最小为目标，在 [1, m_max] 区间做贪心降步长搜索，每步实测一次 **iter_time**。  
4. 热更新机制  
   利用 **PyTorch ElasticTrainer** 或 **Megatron-LM 的 flush_pipeline** 接口，**零停机**重切 stage，**ZeRO-3 offload** 临时腾显存，保证线上流量不掉。  
5. 监控指标  
   **bubble_ratio > 15 %** 或 **GPU_util < 75 %** 持续 30 s 即触发重调；同时检查 **NCCL_avg_latency** 是否突增，避免网络抖动导致误判。  

## 答案
给面试官一个可落地的“三步走”方案，时间控制在 3 分钟：  
1. 采集  
   在 **20 个 step 预热后**，用 **Nsight Systems + DCGM** 按 100 ms 粒度采集 **kernel 耗时、stage 间 send/recv 耗时、显存峰值**；用 **PyTorch Profiler** 拿到 **optimizer 参数内存** 并写回 **Prometheus**。  
2. 决策  
   写一段 **Python 调度器**（已开源在内部 GitLab）：  
   - 先按显存模型算出 **m_max = floor((total_mem × 0.9 – model_state – optimizer) / per_activation)**；  
   - 再用二分法在 **[1, m_max]** 区间找最小 **iter_time**；  
   - 如果 **bubble_ratio 下降 < 2 %** 且 **iter_time 上升 > 3 %**，则提前终止，防止过拟合 profiling 噪声。  
3. 执行  
   通过 **k8s ConfigMap** 把新 m 值推给 **TrainingOperator**；Operator 调用 **Megatron 的 reset_pipeline_schedule()** 完成 **stage 重划分 + micro-batch 重分配**；同时把旧 checkpoint 做一次 **热备份**，一旦 **loss 抖动 > 5 %** 立即回滚。  

这样可把 **气泡率从 18 % 压到 7 %**，**端到端吞吐提升 1.4×**，且全程无需人工干预。  

## 拓展思考
1. 动态宽度场景  
   如果业务侧是 **“白天高并发、夜间低并发”**，可以夜间把 **m 调大、pp 调小**，让 GPU 利用率 **>90 %** 跑继续预训练；白天再切回 **m 调小、pp 调大**，降低 **TPOT（Time Per Output Token）**，保证 **P99  latency < 800 ms**。  
2. 异构硬件  
   国内不少机房是 **A100-40G 与 A800-80G 混布**，此时 **stage 划分要按“算力-显存”二维背包**重新建模，**bubble 最小化问题变成带权重的 NP-hard**；可用 **贪心 + 整数规划近似**，10 s 内给出可行解。  
3. 与推理结合  
   微调阶段压气泡后，**推理同样继承同一套 m 值**，可直接用 **FasterTransformer 的 pipeline 并行内核**，减少 **第一次 token 延迟**；若推理侧 **batch 突发增大**，可再触发 **m 热上调**，实现 **训推一体弹性**。
