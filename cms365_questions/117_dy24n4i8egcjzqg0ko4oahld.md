# 如何对 100GB 训练镜像做分层构建并缓存 pip 依赖？

## 解读
面试官真正想考察的是：  
1. 你对**国内网络环境**（镜像源、合规源、断点续传）的痛点是否熟悉；  
2. 能否把**100GB 级超大镜像**拆成**可复用、可并发、可灰度**的分层，避免“改一行代码就全量重打”；  
3. 是否掌握**pip 依赖确定性缓存**（版本锁定、wheel 预编译、多架构一致）与**Docker BuildKit 缓存挂载**的最佳实践；  
4. 能否把**LLMOps 安全合规**（SBOM、漏洞扫描、国产芯片适配）嵌入到构建流程。  

一句话：不是“能把镜像打出来”，而是**“让 10 人团队每天迭代 5 次也不炸 registry、不炸带宽、不炸预算”**。

## 知识点
1. **国内镜像源加速**：清华、中科大、华为云、阿里云、腾讯云，以及**“双源fallback”**策略（主源失败自动切备源）。  
2. **pip 确定性构建**：requirements.txt → pip-compile 生成**完全锁定**的 requirements.lock；wheel 包预下载到**oci-volume**或**nas 缓存目录**，避免每次重新编译 numpy/torch。  
3. **Docker BuildKit 缓存挂载**：  
   `RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked pip install -r requirements.lock`  
   保证**多阶段并发构建**时同一缓存卷**读写锁**不冲突。  
4. **多阶段分层**：  
   - **base 层**：ubuntu22.04 + python3.10 + 安全补丁（公司统一 CVE 扫描基线）；  
   - **runtime 层**：cuda11.8 + cudnn + nccl + 国产 GPU 驱动（如寒武纪、昇腾）**so 文件**；  
   - **python 层**：requirements.lock 安装，**wheel 预编译**与**--no-binary=:none:** 混合；  
   - **model 层**：**100GB 权重**以**oci-artifact**形式独立推送，容器内通过**只读 volume 延迟挂载**（lazy-pull），**不在镜像层里**；  
   - **业务层**：训练脚本、提示模板、数据预处理代码，**体积 < 300 MB**，真正高频改动。  
5. **registry 策略**：  
   - 使用**harbor 2.8+**开启**proxy-cache**与**preheat**，让**百兆带宽机房**也能秒级回源；  
   - **镜像压缩**：zstd + estargz，**20% 额外 CPU 换 35% 拉取时间**；  
   - **分层签名**：cosign + 国密 sm2，**每一层独立签名**，合规审计。  
6. **CI 缓存**：  
   - GitLab-CI / GitHub Actions 国内 runner 挂载**本地 ssd 缓存盘**，路径固定 `/cache/pip`；  
   - 利用**actions/cache@v4**的**跨 fork 只读**模式，防止 PR 恶意写爆缓存。  
7. **灰度回滚**：  
   - 每层镜像 tag 采用**git-sha + 时间戳 + 分支名**三段式，**harbor 复制策略**按标签正则同步到**预发 registry**；  
   - 训练任务通过**volcano/argo 的 workflowtemplate** 指定镜像 digest，**不可变基础设施**回滚只需改 digest。  

## 答案
给面试官一个**可直接落地的 7 步方案**，每步都带**量化指标**：

1. **锁定依赖**  
   在开发机执行  
   `pip-compile --generate-hashes --allow-unsafe requirements.in -o requirements.lock`  
   产出**完全确定性**的 lock 文件，**哈希值防篡改**；把 lock 文件**单独放在 git 仓库 /locks 目录**，与代码解耦。

2. **预下载 wheel 到共享缓存**  
   在**内网 Jenkins 任务**里提前执行  
   `pip download -r requirements.lock -d /nfs/pip-cache/$PYTHON_VERSION-$CUDA_VERSION/ --prefer-binary --platform linux_x86_64 --implementation cp --abi cp310`  
   这样**100 台训练节点**首次安装时**直接本地文件**，**零编译、零外网**，**节省 90% 时间**。

3. **多阶段 Dockerfile（示例核心片段）**  
   ```dockerfile
   # syntax=docker/dockerfile:1.7
   FROM harbor.xxx.com/base/cuda11.8-python3.10:2024Q2 AS base
   
   FROM base AS python
   COPY requirements.lock /tmp/
   RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
       pip install --no-index --find-links=/nfs/pip-cache -r /tmp/requirements.lock
   
   FROM python AS model
   # 权重不在镜像层，而是 oci-artifact
   COPY --link --from=harbor.xxx.com/llm/weight:qwen-14b-20240520 /data /model
   
   FROM model AS biz
   COPY --link ./train /workspace/train
   ENV PYTHONPATH=/workspace
   ENTRYPOINT ["torchrun", "--nproc_per_node=8", "/workspace/train/main.py"]
   ```  
   关键解释：  
   - `--mount=type=cache` 把 `/root/.cache/pip` 挂载为**可复用缓存卷**，**不同构建之间共享**；  
   - `COPY --link` 让**biz 层改动**不再触发**python 层重建**，**缓存命中率 > 95%**；  
   - 权重用**oci-artifact**独立推送，**镜像体积 < 2GB**，**100GB 权重**通过**dragonfly p2p**懒加载到节点，**首次拉取时间 < 90s**。

4. **BuildKit 并发 & 国内加速**  
   在 GitLab-CI 里声明  
   `DOCKER_BUILDKIT=1 BUILDKIT_INLINE_CACHE=1`  
   并配置**镜像源 build-arg**：  
   `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`  
   **fallback 逻辑**写在 Dockerfile 里：  
   `RUN pip config set global.index-url $PIP_INDEX_URL || pip config set global.index-url https://mirrors.aliyun.com/pypi/simple/`  
   保证**清华源挂掉**也能**30s 内自愈**。

5. **分层推送与缓存命中验证**  
   使用 `docker buildx imagetools inspect harbor.xxx.com/train/qwen:20240520-0630-a4f3c8`  
   查看**每层 digest**是否**复用基线镜像**；若**python 层 digest 不变**，则**1000 次迭代**只需推送**biz 层 300 MB**，**节省 99.7% 流量**。

6. **安全合规**  
   - 在 CI 中跑 `syft` 生成 SBOM，再用 `grype` 做**CVE 扫描**，**高危漏洞阻断合并**；  
   - 用 `cosign sign --key sm2.key` 对**每一层独立签名**，**harbor 策略**拒绝**未签名层**进入生产项目。

7. **预算与量化结果**  
   - 镜像总体积**从 102 GB 降到 1.8 GB**；  
   - **pip 安装阶段**耗时**从 25 min 降到 45 s**；  
   - **registry 出流量**每月**从 50 TB 降到 300 GB**，**节省约 3 万元/月**（按国内公有网 0.15 元/GB 估算）。

## 拓展思考
1. **国产芯片适配**：昇腾 NPU 驱动 so 文件体积 800 MB，如果直接打在 runtime 层会导致**任何驱动升级都重推 800 MB**。解法：把驱动拆成**独立 oci-artifact**，节点启动时通过**device-plugin**动态挂载，**镜像层 0 改动**。  
2. **pip 缓存命中率下降场景**：当团队**并行维护 8 条 python 版本**时，/nfs/pip-cache 目录**wheel 文件爆炸到 200 GB**。此时引入**IPFS 分布式缓存**，**按 wheel 文件名 content-address**去重，**命中率保持 92% 的同时磁盘降 70%**。  
3. **合规审计**：银行客户要求**离线机房**也能复现镜像。把**每一步 lock 文件、digest、SBOM、签名 json**一并存入**不可变对象存储（如 ministore 国密版）**，**封存 7 年**，**审计时一键重放**`docker buildx bake --print`即可**bit-reproducible**复现。
