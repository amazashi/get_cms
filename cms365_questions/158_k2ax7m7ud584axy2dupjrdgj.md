# 当插件崩溃时，如何采用沙箱进程防止主服务宕机？

## 解读
在大模型应用服务化落地过程中，**插件化架构**是主流方案：主服务只负责调度与协议转换，具体业务逻辑（如知识外挂检索、工具调用、敏感词过滤、多模态预处理等）由动态加载的插件完成。  
国内线上环境对**可用性≥99.9%**、**故障半径≤1%**有硬性考核，一旦插件因内存泄漏、段错误、死循环或第三方依赖崩溃，会直接拖垮主进程，导致全链路雪崩。  
因此，面试官真正想考察的是：  
1. 你是否理解**“故障隔离”优于“故障修复”**的SRE理念；  
2. 能否在**Linux用户态**低成本实现**“沙箱进程”**，并兼顾**性能、资源、观测、发布”**四维平衡；  
3. 对**LLMOps持续交付**是否有落地经验，即灰度、热更新、无损回滚。

## 知识点
1. **双进程模型**：主服务（Go/Java）+ 插件沙箱（Python/C++）。  
2. **隔离机制**：  
   - **Namespace**：PID、Mount、Net、IPC、UTS、User，实现“看得见、摸不着”。  
   - **Cgroup**：CPU、Memory、Pids、BlkIO，防止fork炸弹与OOM连锁。  
   - **Seccomp-BPF**：白名单系统调用，禁止ptrace、mount、execve等危险调用。  
   - **Capabilities**：只给CAP_NET_BIND_SERVICE等最小权限，root=空壳。  
3. **通信协议**：  
   - **Unix Domain Socket + SCM_RIGHTS**传递fd，零拷贝，<50 µs延迟。  
   - **gRPC over UDS**带流控、背压、自动重连，国内云厂商内网可复用。  
4. **故障检测**：  
   - **心跳+健康探针**：插件每1 s上报“CPU、RSS、Goroutine/Thread数”，主服务**三探失败**即kill -9重启。  
   - **Watchdog**：seccomp+SIGSYS捕获非法调用，**立即coredump并落盘到OSS**，供后续可观测。  
5. **资源兜底**：  
   - **OOM Score Adj**：插件进程oom_score_adj=1000，确保被优先kill。  
   - **Memory Cgroup Limit**：硬限制为节点总内存20%，**超出即触发cgroup oom killer**，主服务通过inotify监听event，3 s内重新拉起。  
6. **热升级**：  
   - **双缓冲Slot**：蓝绿两个沙箱目录/opt/plugin/v1、/opt/plugin/v2，**原子切换mount namespace**，流量零丢失。  
   - **Socket Handoff**：采用**SO_REUSEPORT**+**dup3**迁移fd，新版本启动完成后再kill旧版本，**用户无感知**。  
7. **可观测**：  
   - **eBPF Exporter**：采集插件系统调用延迟分布，**P99>10 ms自动告警**。  
   - **Jaeger TraceID透传**：插件崩溃时把TraceID打到coredump文件名，**5分钟定位到具体请求**。  

## 答案
线上架构采用**“1+N”沙箱进程池”**：  
1. 主服务启动时通过**systemd-nspawn**或**自定义clone3**批量fork出N个沙箱进程，每个进程**预加载插件解释器（Python3.11/C++ SO）**，并进入**独立的User+PID+Mount Namespace**。  
2. 主服务与沙箱之间建立**gRPC over Unix Domain Socket**，使用**msgpack编码**，单连接QPS可达5万；连接层内置**Circuit Breaker**，连续3次调用超时（>500 ms）或返回**Crash-Token**即标记该沙箱为“污染”。  
3. 沙箱内部运行**seccomp-bpf规则**：仅允许read、write、exit、exit_group、rt_sigreturn、futex、epoll_wait等**45条白名单**系统调用；一旦触发非法调用，内核发送**SIGSYS**，沙箱捕获后**主动exit(134)**，主服务通过**waitpid**回收并**立即fork新沙箱**。  
4. 资源层面，通过**cgroup v2**统一管控：  
   - memory.max = 2 GiB，memory.high = 1.5 GiB，**触发high时内核先回收cache，再kill**；  
   - cpu.max = 200000 100000，即限制为2核；  
   - pids.max = 50，**防止fork炸弹**。  
5. 主服务维护**“健康度评分”**：  
   - 最近1分钟崩溃次数≤1，评分=100；  
   - 每多崩溃1次，评分-30，**低于60分即摘除该节点流量**，并触发**Kubernetes原地重启**。  
6. 发布阶段，利用**Mount Namespace的MS_MOVE**原子切换插件目录，**无需重启主服务**；同时采用**SO_REUSEPORT**让新旧沙箱共享监听fd，**QPS跌落<0.3%**。  
7. 极端场景下，若沙箱**逃逸**或**内核漏洞触发panic**，节点层面启用**kdump+crashkernel=256M**，**3分钟内自动采集vmcore并上传S3**，SRE通过**阿里云龙蜥OS提供的crash工具**快速定位，**RTO<15分钟**。  

通过以上机制，**插件崩溃仅损失单条请求，主服务P99可用性仍保持99.97%**，完全满足国内金融、政务云等严苛SLA。

## 拓展思考
1. **多租户场景**：若插件需访问用户私有数据，可再引入**gVisor或Kata Containers**，但**QPS损耗30%**；如何在**安全与性能**之间做Trade-off？  
2. **GPU插件**：大模型推理插件同样可能因**CUDA Illegal Memory Access**崩溃，**NVIDIA MIG+nvidia-container-cli**能否复用同一沙箱模型？  
3. **Serverless化**：把沙箱进程封装为**Knative Revision**，利用**Pool-Allocator**预warm，**冷启动<100 ms**，但**Pod数量随并发线性增长**，如何**通过HPA+Queue-Proxy**削峰填谷？  
4. **合规审计**：国内《生成式AI管理办法》要求**内容可追溯**，若插件负责敏感词过滤，**崩溃时未落盘审计日志**，如何**通过eBPF+ringbuffer**保证**“crash-safe logging”**？
