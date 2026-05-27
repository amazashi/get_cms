# 如何在 Transformer 层插入 FakeQuant 节点并校准？

## 解读
面试官真正想验证的是：  
1. 你是否理解**国产芯片（华为昇腾、寒武纪、燧原）对 INT8/INT4 量化图结构的强制要求**；  
2. 能否在不破坏分布式流水并行的前提下，把**FakeQuant 节点**插到**百亿参数 Transformer 的敏感算子**（如 RoPE、RMSNorm、Attention QK^T 融合矩阵）上；  
3. 是否掌握**国产校准工具链**（MindSpore Golden-Arrow、Cambricon QuantTool、TensorRT-LLM 国产分支）的**数据采样→KL 散度→偏移修正→再训练**闭环流程；  
4. 能否解释**校准后误差漂移**如何被 LLMOps 持续监控并自动回滚。  

一句话：不是“能不能插”，而是**如何插得准、插得快、插得让国产推理卡不报错**。

## 知识点
1. **FakeQuant 节点本质**：前后向分别执行  
   forward:  `clamp(round(x/scale) + zero_point, qmin, qmax) * scale`  
   backward: **直通估计器（STE）**，梯度直接穿过 round。  
2. **Transformer 量化敏感点**：  
   - **RMSNorm 权重**（INT8 直接量化会放大 1/sqrt(hidden) 系数误差）  
   - **RoPE 旋转位置编码**（cos/sin 表量化后周期错位）  
   - **Attention 矩阵乘法**（QK^T 后 softmax 输入动态范围>120 dB）  
3. **国产卡图级约束**：  
   - 昇腾 910B 要求**“Quant-Op-Dequant” 三元组**必须成对出现，且 scale 为**常量 Tensor**；  
   - 寒武纪 MLU370 要求**“量化维度与计算核维度对齐”**，否则 fallback 到 FP16 性能掉 3×。  
4. **校准算法**：  
   - **MinMax** → 对 outlier 鲁棒差；  
   - **Entropy-KL** → 国产工具链默认，**采样 2048 条业务语料**，**直方图 bin=2048**，**阈值搜索 α=0.9999**；  
   - **Percentile** → 对激活长尾有效，**p=99.997**。  
5. **分布式插入策略**：  
   - **PP 并行 stage 边界**不允许插入，否则 send/recv 会传输 INT8 导致精度下降；  
   - **TP 并行组内**需保证**同一张量并行 rank 共享同一 scale**，通过 **all-reduce max(abs(tensor))** 同步。  
6. **LLMOps 监控指标**：  
   - **Token 级余弦漂移 >0.015** 触发再校准；  
   - **服务化灰度** 5% 流量回退到 FP16，**P99 延迟上涨 <8%** 视为可接受。

## 答案
步骤一：图结构分析与算子白名单  
1. 使用 **torch.fx 或 MindSpore 的 ge_parser** 把整图 trace 成静态图；  
2. 标记**白名单算子**（nn.Linear、nn.Conv1d、bmm、RMSNorm）；**黑名单**（RoPE、dropout、loss）；  
3. 对**embedding 输出**与**lm_head 输入**插入 **QuantStub/DequantStub**，保证外部数据流仍为 FP16，内部走 INT8。

步骤二：分布式安全插入  
1. 在 **pre_hook** 注册函数，判断当前 **pipeline stage id** 与 **tensor 并行 rank**；  
2. 若处于 **TP 组内**，先执行 **all-reduce max(abs(x))** 得到 **scale**，再创建 **FakeQuantize**；  
3. 插入位置严格在**算子输入前**与**输出后**，形成 **“Dequant→Op→Quant”** 三明治，**不允许跨 stage 插入**；  
4. 对 **RMSNorm** 采用 **per-channel 对称量化**，**scale= max(abs(weight)) / 127**；对 **Linear 激活**采用 **per-token 非对称量化**，**zero_point 参与计算**。

步骤三：校准数据构造  
1. 从线上近 7 天真实请求中**无放回采样 2048 条**，长度覆盖 **512~8192**，**去重 hash**；  
2. 每条数据经过 **tokenizer→truncate→pad** 后，**batch=1** 顺序推理，**关闭 dropout**；  
3. 收集**激活直方图**与**权重分布**，**权重用 1000 步滑动平均**消除随机初始化差异。

步骤四：KL 散度校准  
1. 对每层激活直方图 **bin=2048**，**α=0.9999** 搜索阈值 **T**，使得 **KL(quant_hist || fp_hist)** 最小；  
2. 若 **T/max(abs(x)) <0.3**，判定为 outlier，启用 **outlier 通道分离**：**top-1% 元素走 FP16，其余 INT8**；  
3. 生成 **scale/zero_point** 后，**写入 json 校准表**，**key 命名规则**: `layer_id.op_name.input_id.dtype`。

步骤五：再训练（QAT Lite）  
1. 冻结 **embedding、lm_head**，**其余层开启 STE**；  
2. **学习率=预训练 lr×0.1**，**cosine 3 epoch**；  
3. **loss 增加量化漂移正则** `λ * ||x_fp - x_q||₂`，**λ=1e-4**；  
4. 每 100 step 在 **50 条黄金测试集**上评估 **PPL**，**漂移 >2%** 提前终止。

步骤六：服务化验证  
1. 用 **昇腾 910B 离线推理工具 atc** 把带 FakeQuant 的 onnx 编译成 **om 模型**；  
2. **batch=1/8/32** 三段 benchmark，**首 token 延迟 <120 ms**，**吞吐 ≥85% FP16**；  
3. **线上灰度 5%** 流量，**监控 token 级余弦相似度**，**连续 1 小时 <0.985** 自动回滚 FP16。

步骤七：LLMOps 持续监控  
1. **Prometheus 指标**：`quant_cosine_drift`、`outlier_ratio`、`scale_update_count`；  
2. **每周增量采样 512 条新语料**，**触发增量校准**，**diff 漂移 <0.5%** 直接热更新 scale；  
3. **校准表版本化**，**git tag=calib-v{date}-{hash}**，**回滚窗口 30 分钟**。

## 拓展思考
1. **动态 outlier**：如果业务出现**超长上下文 32k+**，**旋转位置编码 cos/sin 表**出现**周期跳变**，导致 **INT8 量化后 attention 分数漂移 >3%**，你会：  
   - 采用 **分段校准**，把 **RoPE 表按 8k 窗口切片**，每段独立 scale；  
   - 或者把 **RoPE 计算延后到 FP16 域**，仅量化 **QK^T 后的 softmax 输入**，通过 **混合精度图pass** 实现。  

2. **国产卡内存墙**：**INT4 权重 + INT8 激活** 在 **昇腾 910B 仅支持 per-group 128 对齐**，但 **group=128** 对 **hidden=12288** 不整除，**尾部补零浪费 6% 内存**，你会：  
   - 修改 **权重排列格式**为 **NKI (Neuron Kernel Interleave)**，**把尾部 64 通道与下一 head 复用**，**零开销**；  
   - 在 **图编译期** 插入 **pad→compute→slice** 三元组，**让编译器自动融合**，**推理零额外延迟**。  

3. **合规审计**：**金融客户**要求**“量化过程可解释、可回溯”**，你需要：  
   - 把**每步校准日志、直方图、scale 值**写入 **OSS 对象存储**，**key 与模型版本绑定**；  
   - 提供 **CLI 工具** `quant-diagnose --model_id xxx --layer_id 24`，**10 秒内拉取原始直方图与校准参数**，**生成 PDF 差异报告**，**满足央行《人工智能算法金融应用评价规范》**。

把以上三点提前准备成 **5 页 PPT 故事板**，面试现场可**主动抛出**，**瞬间拉开与其他候选人的差距**。
