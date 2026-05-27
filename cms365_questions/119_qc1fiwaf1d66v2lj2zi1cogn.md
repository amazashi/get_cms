# 当监管部门要求出具算法备案表时，如何一键导出训练数据来源？

## 解读
在国内做百亿/千亿参数大模型落地，**算法备案**是《互联网信息服务算法推荐管理规定》的硬性要求。备案表里“训练数据来源”一栏必须**逐条列出原始数据名称、采集方式、授权链路、去标识化策略、敏感字段清洗规则**，且要能**一键导出**供现场核查。面试官问“一键导出”，核心考察两点：  
1. 你是否把**数据血缘**做成了**可追踪、可审计、可快照**的闭环；  
2. 你是否提前把**合规元数据**嵌进了LLMOps 流水线，而不是事后补录。

## 知识点
1. **数据血缘图谱**：用**Apache Atlas**或**OpenLineage**在HDFS/OSS路径、Spark任务、Kafka Topic、API回灌口之间建立**R2R（Record-to-Result）**链路，保证任何一条样本都能反向定位到原始文件。  
2. **合规元数据规范**：在**Hive Metastore**新增一级**compliance**库，字段包括**data_source_id、consent_type、personal_info_flag、retention_days、legal_basis、deletion_log**，所有入湖任务强制**ALTER TABLE SET TBLPROPERTIES**。  
3. **授权链路快照**：每次数据版本升级时，由**DataHub**触发**GitLab CI job**，把**授权合同PDF、脱敏脚本SHA256、DPIA报告**一并存入**OSS合规桶**，路径命名规则：  
   `s3://{project}/compliance/{date}/data_source_{id}/{version}/`  
   并返回**manifest.json**供外部系统调用。  
4. **一键导出服务**：基于**FastAPI**封装**合规中台**接口`/export/data_lineage`，入参`model_name`、`model_version`、`start_date`、`end_date`；底层执行：  
   - 查询**Atlas**拿到**qualifiedName**列表；  
   - 拼接**manifest.json**下载链接；  
   - 生成**CSV+ZIP**双格式，CSV供人工核对，ZIP含原始授权文件；  
   - 返回**signed URL**与**SHA256校验值**，全程**HTTPS+STS临时密钥**，满足**等保三级**审计要求。  
5. **监管字段映射**：CSV列头必须**与网信办模板100%对齐**，包括**数据来源主体、数据规模、核心字段、敏感级别、采集场景、合法性说明**，缺失字段自动标红并阻断导出，防止“带病提交”。

## 答案
示范回答（可直接用于面试）：

“我们在LLMOps 流水线里预埋了**合规元数据**与**数据血缘**双通道。具体做法是：  
第一步，**数据入湖**时通过**Atlas Hook**自动抓取Spark SQL的input/output，把**OSS路径+脱敏任务ID**写入**血缘表**；  
第二步，**授权文件**经法务上传后，由**DataHub**触发CI，把**合同、DPIA、脱敏脚本**打包成**manifest**存到**合规桶**，并在**Hive Metastore**打上**data_source_id**标签；  
第三步，模型微调前，**训练数据快照**会记录**manifest列表**到**Model Card**的`compliance`字段；  
第四步，当监管要求导出时，我调用自研的`/export/data_lineage`接口，传入**模型版本**与**时间窗口**，系统**30秒内**返回**CSV+ZIP**压缩包，内含**完整授权链路与脱敏证明**，**SHA256**与**时间戳**自动写入**备案系统**，实现真正的一键导出。”

## 拓展思考
1. **动态数据回灌场景**：如果业务方通过**API回灌**实时数据，需在**Kafka Connect**侧增加**consent_id**头字段，**Flink CDC**消费时把该字段写进**Hudi**的**meta column**，否则回灌数据无法关联授权链路，导致导出缺项。  
2. **多租户隔离**：集团内不同子公司共用底座时，**Atlas**的**typeName**要加**tenant**前缀，防止A公司导出时越权拿到B公司**敏感授权文件**，触发**数据跨境**合规风险。  
3. **自动化合规评分**：可基于**manifest.json**的**字段完整度、授权剩余有效期、敏感级别**训练一个小模型，**提前30天**预警“备案表即将失效”，把**被动应对**转为**主动治理**。
