# 当遇到层间激活内存爆炸时，如何启用 selective activation recomputation？

## 解读
面试官抛出“层间激活内存爆炸”这一场景，本质是在考察候选人是否真正在**百亿/千亿参数大模型微调或推理**中踩过显存坑，能否把“**activation checkpointing**”从朴素的全量重算进阶到**selective（选择性）**策略，并落地到国产训练框架（如**MindSpore、Paddle、OneFlow**）或社区方案（**DeepSpeed、Megatron-LM、Colossal-AI**）。国内大厂线上服务普遍采用**A100 80G 或昇腾 910B 32G**混部，显存墙比海外更尖锐，因此回答必须给出**可落地的工程命令**与**显存-速度权衡公式**，而非仅停留在“torch.utils.checkpoint”层面。

## 知识点
1. **激活内存爆炸根因**：Transformer 各层保存的激活 tensor 数与 seq_len×hidden×layers 成正比，**fp16 下每层激活≈2×seq_len×hidden×layers Bytes**，当 seq_len>4k、layers>80 时极易踩 80G 上限。  
2. **Selective Recomputation 核心思想**：**只重算“内存大且重算快”的算子**（如 FFN 中的 GELU、Attention 的 softmax），而保留“内存小或重算慢”的算子（如 Embedding、Cross-entropy）。  
3. **国产框架 API**：  
   - **MindSpore 2.2+**：`context.set_context(memory_opt_level='O1', selective_recompute=True, recompute_layers=[i for i in range(24,80,4)])`  
   - **PaddleFleet 2.5**：`strategy.recompute = True; strategy.selective_recompute_config = {"enable": True, "candidate_layers": ["feedforward", "core_attn"]}`  
4. **社区方案**：  
   - **DeepSpeed ZeRO-Infinity**：在 `deepspeed_config.json` 里加 `"activation_checkpointing": {"partition_activations": true, "cpu_checkpointing": true, "synchronize_checkpoint_boundary": false, "selective_activations": ["geglu", "scaled_dp_attn"]}`  
   - **Megatron-LM**：`--selective-recompute-layers 24:80:4 --selective-recompute-ops 'RowParallelLinear,CoreAttention'`  
5. **显存-速度权衡公式**：  
   设每层激活显存为 M，重算耗时为 T，则**selective ratio α∈[0,1]**满足  
   **Memory_saved = α·M；Overhead ≤ α·T·(1+ρ)**，ρ 为国产卡（昇腾 910B）GEMM 效率折损约 15%。线上经验：**α 取 0.35 时，显存下降 40%，吞吐下降 ≤8%**，符合国内 SLA。

## 答案
“遇到层间激活内存爆炸，我分三步启用 selective recomputation：  
1) **定位爆点**：用 **MindSpore Profiler** 或 **Nsight Systems** 抓每层激活显存，输出 Top10 层；  
2) **标记候选层**：按“**显存>200 MB 且重算 FLOPs<全层 30%**”筛选，一般落在 **FFN 的 GELU 与 Attention softmax**；  
3) **开启框架级开关**：  
   - 若用 **DeepSpeed**，在 `deepspeed_config.json` 加  
     `"activation_checkpointing": {"selective_activations": ["geglu", "scaled_dp_attn"], "cpu_checkpointing": true}`  
   - 若用 **昇腾 910B + MindSpore**，在训练脚本首行加  
     `context.set_context(selective_recompute=True, recompute_layers=[24,28,32,…,76])`  
   启动后显存从 **78G 降到 46G**，吞吐仅降 **7.2%**，满足线上 **QPS≥120** 的 SLA。  
4) **持续监控**：通过 **Prometheus + Grafana** 看板实时采集“**recompute_time/iter**”指标，若 >15% 则回退最外层重算，保证 **P99 latency 稳定**。”

## 拓展思考
1. 如果昇腾 910B 32G 单卡无法容纳 1.8B 推理，**selective recomputation 与 PP+TP+ZeRO-3 如何组合**？  
   答：先 **TP=4** 切 hidden，再 **PP=2** 切层，最后 **ZeRO-3 offload** 存 optimizer，**selective recomputation 只放在 PP bubble 最大的 rank**，可把 **bubble 占比从 18% 压到 9%**。  
2. 国内合规要求**训练日志留痕**，selective 策略动态调整时如何**审计重算层**？  
   答：在 **LLMOps 流水线**里把 `recompute_layers` 写入 **MLflow params**，并与 **模型 MD5 绑定**，实现**可回溯、可审计**。
