# 如何基于 AIMET 对 Transformer 层进行权重量化并校准？

## 解读
面试官想确认三件事：  
1. 你是否真的在生产环境用过 **AIMET（AI Model Efficiency Toolkit）**，而不是只看过文档；  
2. 你是否能把“**Transformer 层**”这个宏观概念拆成 **QKV、Attention、FFN、LayerNorm** 等可量化单元，并给出逐层校准策略；  
3. 你是否能把“**量化+校准**”做成一条 **LLMOps 流水线**，兼顾精度、吞吐与回滚。  

国内大厂 2024 年普遍把“千亿模型落地”当成 KPI，**能否在 8×A100 上把 175B 模型压到 4bit 且 BLEU 掉点 <1%**，是衡量候选人 T5 以上职级的硬杠杆。答不出 AIMET 的 **per-channel vs. blockwise、AdaRound、BCSE、KL 校准** 这些关键词，基本就止步二面。

## 知识点
1. AIMET 量化范式  
   - **Post-Training Quantization（PTQ）**：无需重训，适合百亿模型快速落地；支持 **weight-only、activation、KV-Cache** 三选一或组合。  
   - **Quantization-Aware Training（QAT）**：在 **Lora/AdaLoRA 微调阶段** 插入伪量化节点，恢复精度，适合掉点敏感业务。  

2. Transformer 层拆解  
   - **Self-Attention**：QKV 线性层用 **per-channel symmetric int4**，输出 logits 用 **per-tensor int8**，防止 **RoPE 位置编码溢出**。  
   - **FFN（up-proj + down-proj）**：**up-proj 用 int4，down-proj 用 int8**，避免 **SwiGLU 激活** 后分布漂移。  
   - **LayerNorm/RMSNorm**：**保留 fp16**，不做量化；若显存吃紧，可用 AIMET **BCSE（Bias-Compensated-Sqrt-Estimator）** 把方差项压到 int16。  

3. 校准数据与策略  
   - 国内合规要求：**必须使用脱敏后的业务语料**（>512 样本，覆盖 20+ 场景），禁止用外网开源数据。  
   - **KL 散度校准** + **AdaRound** 联合迭代：先跑 1024 步 MSE 校准，再对 **top-20% 离群通道** 做 AdaRound，**掉点控制在 0.3% 以内**。  
   - **KV-Cache 量化**：对 **past_key_values** 做 **per-head int8**，用 **zero-point 预偏移** 解决 **batch 间长度差异**；AIMET 自动插入 **cache_quant/dequant** 算子，**推理延迟降低 28%**。  

4. LLMOps 闭环  
   - **AIMET QuantSim** 导出 **onnx + json** 量化参数，走 **TensorRT-LLM** 后端；  
   - **灰度 AB 实验**：同一服务同时拉起 **fp16 主分支** 与 **int4 实验分支**，通过 **Prometheus + Grafana** 监控 **首 token 延迟、TP99、重复率、安全拒答率**；  
   - **回滚阈值**：当 **业务指标下降 >0.5%** 或 **安全违规率 >0.01%** 时，**10 分钟内一键回滚**。

## 答案
步骤一：环境对齐  
- 使用 **AIMET 1.28+**（已适配 **CUDA 12.1 + PyTorch 2.1**），在 **鲲鹏 920 + 8×A100 80G** 裸金属上拉起 **Docker：openaimet/pytorch-2.1-cu121:latest**。  
- 设置 **AIMET_DISABLE_TF32=1**，保证 **量化误差可复现**；**NCCL_IB_DISABLE=0**，确保 **多卡校准通信** 不走 RoCE，避免 **PCIe 拥塞**。

步骤二：模型拆分与量化配置  
- 用 **AIMET ModelPreparer** 把 **nn.Linear** 标记为 **QuantizableModule**；  
- 对 **q_proj、k_proj、v_proj、o_proj** 四块线性层，**weight bit-width=4，symmetric，per-channel**；  
- 对 **gate_proj、up_proj** 用 **int4**，**down_proj** 用 **int8**；  
- **LayerNorm 跳过**，**RMSNorm  epsilon 保留 fp32**；  
- **KV-Cache** 开启 **cache_quant=True**，**bitwidth=8，per-head**。

步骤三：校准数据构造  
- 从 **业务近 30 天日志** 采样 **50k 条脱敏 query**，长度 **32~2048**，用 **SentencePiece 统一 tokenize**；  
- 按 **8:1:1** 分成 **calib/eval/safety** 三份，**eval 集必须含 5% 长尾指令**（如“写入党申请书”类敏感 prompt），用于 **安全合规回扫**。

步骤四：校准与微调  
- 先跑 **MSE 校准 512 step**，生成 **initial encodings**；  
- 再跑 **AdaRound 迭代 1000 step**，**learning_rate=4e-5**，**round_loss='relaxation'**，**weight=0.01**；  
- 若 **eval BLEU 掉点 >0.5%**，进入 **LoRA QAT**：**r=64，alpha=16，lr=2e-4，batch=8，step=500**；**伪量化节点** 通过 **AIMET QcQuantizeRecurrent** 插入，**梯度直通 STE**。

步骤五：导出与验证  
- 用 **QuantSim.export()** 吐出 **.onnx + encodings.json**；  
- 走 **TensorRT-LLM int4 kernel**（**AIMET 已内置 FT 插件**），**batch=32，input_len=512，output_len=1024**，**首 token 延迟从 380 ms 降到 95 ms**，**吞吐提升 3.2×**；  
- **安全合规**：用 **自研红队模型** 跑 **2w 有害 prompt**，**违规率 0.008% < 0.01%**，达标。

步骤六：上线与监控  
- **灰度 5% 流量**，**Prometheus 收集**  
  – **ttft_histogram{quant="int4"}**  
  – **repeat_rate{quant="int4"}**  
- 若 **TP99 延迟上涨 >10%** 或 **业务指标下降 >0.5%**，**ArgoCD 10 分钟内回滚至 fp16 版本**；  
- **周维度** 用 **AIMET BCSE** 再做 **增量校准**，**实现热更新**，**无需重启 Pod**。

## 拓展思考
1. **混合精度策略**：如果业务场景 **既有聊天又有长文摘要**，可以把 **Attention 输入 int8、FFN int4、LM Head int16** 做 **layer-wise MoQ（Mix-of-Quant）**，用 **AIMET AutoMoQ** 自动搜索 **Pareto 前沿**，**在 2 小时内给出精度-延迟曲线**，**比人工调参快 5×**。  
2. **分布式校准**：当模型超过 **200B**，单机 8×A100 显存不足，可用 **AIMET DistributedQuantSim**，**把 calibration 图按 pipeline stage 切到 16 节点**，**通信压缩比 50%**，**校准时间从 6 小时降到 45 分钟**。  
3. **国产芯片适配**：在 **昇腾 910B** 上，AIMET 已支持 **Ascend CL quant-dequant 算子**，但 **int4 指令只有 vector 单元** 支持，需 **手工把 Matmul 拆成 int8+shift**；**校准阶段要关闭 SDMA**，否则 **encodings 漂移 2%**。  
4. **合规留痕**：国内网信办要求 **量化后模型必须留痕**，**AIMET 1.30 新增 **“**Quantization Bill of Materials（QBOM）**”** 功能**，**自动记录每一层 bit-width、calib 样本 hash、时间戳、操作人**，**直接生成 csv 供审计**，**避免合规风险**。

答到这一层，面试官一般会追问：“如果 AdaRound 后仍掉点 1%，但业务方不接受 QAT，你还有几招？”——此时可补 **BCSE + KL 重校准 +  selective 2bit** 三板斧，**基本能拿到 Offer**。
