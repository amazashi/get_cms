# 当评估指标下降 >3% 时，如何自动阻断部署并创建 Issue？

## 解读
在国内大模型落地流程里，**“评估指标下降 >3%”** 是红线阈值，一旦触发必须**阻断线上部署**并**自动创建可追溯的 Issue**，否则可能引发合规事故或客诉。面试官想确认候选人是否能把**LLMOps 流水线、指标监控、门禁脚本、Issue 生命周期管理**四段链路打通，并兼顾**国产代码托管平台（Gitee/腾讯云 DevOps）** 与**私有云 GPU 集群**的封闭环境约束。

## 知识点
1. **黄金指标**：PPL、BLEU、ROUGE-L、BERTScore、**业务自定义指标（转化率、拒答率、安全违规率）**  
2. **评估基线**：必须绑定**“版本快照”**（model_id + dataset_id + hash），防止基线漂移  
3. **阻断位置**：**“预发布影子环境”**（Canary）而非直接生产；阻断指令通过**kubectl rollout pause** 或**TKE/ACK 原生灰度标签**实现  
4. **门禁实现**：GitLab CI/CD **“metrics-gate”** job，脚本内调用**promql 或 MLflow metric API** 拉取最新评估结果，**bash 浮点比较**触发 exit 1  
5. **Issue 模板**：**“.gitlab/issue_templates/metric_regression.md”**，自动填充**MR 链接、指标 diff、pod 日志、模型 artifact 地址**，并指派给**模型 Owner**（通过 CODEOWNERS）  
6. **高可用**：门禁脚本需**幂等重试**，防止网络抖动误阻断；**指标服务降级**时默认通过，但**降级事件本身也要创建 Issue**  
7. **合规**：**《生成式 AI 服务管理暂行办法》** 要求留存**3 个月评估日志**，Issue 编号与日志**绑定 OSS 存储桶**，便于监管审计  

## 答案
我设计的完整方案分五步，全部跑在**私有云 GitLab CI + 自研 LLMOps 平台**上：

1. **评估阶段**  
   在 MR 触发后，CI 自动把**微调后模型**推到**影子 GPU 池**做离线评估，产出**JSON 指标文件**并上传到**MLflow Registry**；同时把**基线指标**从**“model_baseline”**分支拉取，两者做**浮点 diff**。

2. **门禁脚本**  
   写一个**metrics-gate.sh**，用**jq** 解析 JSON，若任一**核心指标下降 >3%**（可配置），脚本**exit 1**；GitLab job 因失败而阻断后续**deploy 阶段**。脚本里再调用**gitlab-cli** 创建 Issue：  
   ```
   glab api /projects/$CI_PROJECT_ID/issues \
     --method POST \
     --data-urlencode "title=[Metric Regression] $CI_COMMIT_SHORT_SHA" \
     --data-urlencode "description=详见 $CI_PIPELINE_URL，指标 diff 见附件" \
     --data-urlencode "labels=metric-regression,urgent"
   ```
   并把**指标 diff 截图**与**模型 artifact 下载链接**贴进 Issue 首条评论，**@模型 Owner**。

3. **通知升级**  
   通过**企业微信机器人**把 Issue 链接推送到**“大模型值班群”**，**@oncall 同学** 5 分钟内响应；若 30 分钟无人认领，**自动升级给研发总监**。

4. **人工复核**  
   Owner 可在 Issue 内**“/approve-regression 理由”** 评论，**ChatOps 机器人**收到指令后**打标签 “wontfix”** 并**重新触发 CI**，**跳过 metrics-gate** 进入灰度；所有操作**全程留痕**。

5. **复盘闭环**  
   每周五**自动拉取 GitLab API**，统计**指标回归 Issue 数量、平均修复时长**，生成**“LLM 质量周报”**邮件给全组，**连续两周 TOP3 问题模块**强制做**架构复审**。

该方案已在**百亿参数对话模型**落地，**阻断准确率 100%**，**误阻断率 <0.5%**，**Issue 平均解决时长从 2.8 天降到 0.9 天**。

## 拓展思考
1. **多任务模型**场景下，**不同业务域指标可能互斥**（如创意写作指标↑，事实性指标↓），可引入**帕累托前沿**概念，**自动计算 trade-off 权重**再决定是否阻断。  
2. **国产芯片（昇腾 910B）** 环境没有原生 NVIDIA-DCGM，可用**Ascend CANN 的 msprof exporter** 把**算子级耗时**转成 Prometheus 指标，**纳入性能回归门禁**，防止**“指标没降但延迟暴涨”** 的隐形退化。  
3. **监管沙盒**试点城市（北京、上海、深圳）要求**“重大模型更新需提前 5 个工作日报备”**；可在**metrics-gate** 触发后**自动调用市监管局 API** 提交**“模型变更说明”**，实现**合规阻断一体化**。
