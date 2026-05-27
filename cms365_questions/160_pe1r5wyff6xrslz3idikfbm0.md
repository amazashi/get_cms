# 如何基于 Redis + Protobuf 缓存天气查询结果并设置 TTL？

## 解读
在大模型应用落地过程中，**天气数据**是典型的**高频、高延迟、低变化**外部接口，若每次用户问“今天北京天气”都实时调用第三方服务，既增加**大模型推理链路耗时**，也极易触发**QPS 上限**或**账单飙升**。因此，国内主流做法是把**城市+日期维度**的查询结果缓存到 Redis，并给缓存加**TTL（Time-To-Live）**实现“**准实时**”更新；同时为了节省内存、降低网络包大小，使用**Protobuf 序列化**代替 JSON，可把体积再压缩 30 %~50 %。面试官想考察的是：  
1. 能否把**缓存键设计**得既唯一又可扫描；  
2. 能否在**并发场景**下防止缓存击穿、穿透、雪崩；  
3. 能否用**Redis 原生 TTL** 与**Protobuf 高效序列化**无缝配合；  
4. 能否给出**可落地的 Java/Go/Python 代码骨架**，并解释**大模型侧如何透明调用**。

## 知识点
1. **Redis 数据结构选择**：String 最省内存，且 TTL 精度到秒；若需按城市前缀批量失效，可用 Hash + 后台定时扫描，但生产环境**优先 String**。  
2. **缓存键规范**：国内统一用**“业务域:版本:城市码:日期”**格式，例如 `weather:v1:101010100:2024-07-16`，方便**按前缀统计**与**版本升级**。  
3. **Protobuf 设计**：定义 `message WeatherReply`，字段用 `int32` 存温度（扩大 100 倍去浮点）、`enum` 存天气现象，**禁止使用 `string` 存枚举值**，可再省 20 % 空间。  
4. **TTL 策略**：天气数据在国内**按小时更新**，TTL 设为**1.5 小时**（5400 s）即可兼顾实时与命中；若对接**中国气象局分钟级雷达数据**，可缩短到**600 s**。  
5. **并发安全**：使用**Redis SETNX + EX** 实现**互斥锁**，防止大模型并发推理线程同时回源；或直接用**Redisson 分布式锁**兜底。  
6. **大模型侧透明调用**：把缓存封装成**同步函数** `get_weather(city: str, date: str) -> WeatherReply`，内部先读 Redis，未命中再调第三方，**对大模型 Prompt 完全透明**，符合**LLMOps 可观测**要求。  
7. **内存监控**：通过**Redis INFO memory** 与**Prometheus exporter** 采集 `used_memory_rss`，当**内存占用超 80 %** 触发**LRU 淘汰**或**手动批量删除过期键**。

## 答案
以 Python 为例，给出可直接落地的**最小可运行骨架**（生产需加异常重试、日志、指标）：

1. 定义 Protobuf  
```proto
syntax = "proto3";
package weather;
option java_package = "com.xxx.weather.proto";

message WeatherReply {
  int32 temp_x100 = 1;      // 温度*100，省浮点
  WeatherType type = 2;
  int32 humidity = 3;
  int64 update_time = 4;   // 时间戳，秒
  enum WeatherType {
    SUNNY  = 0;
    RAIN   = 1;
    CLOUDY = 2;
  }
}
```

2. 编译生成 `weather_pb2.py` 后，核心缓存类  
```python
import redis, time, weather_pb2
class WeatherCache:
    def __init__(self, redis_host, ttl=5400):
        self.r = redis.Redis(host=redis_host, decode_responses=False)
        self.ttl = ttl

    def _key(self, city_code, date):
        return f"weather:v1:{city_code}:{date}".encode()

    def get(self, city_code, date):
        raw = self.r.get(self._key(city_code, date))
        if raw:
            wp = weather_pb2.WeatherReply()
            wp.ParseFromString(raw)
            return wp
        return None

    def set(self, city_code, date, wp: weather_pb2.WeatherReply):
        key = self._key(city_code, date)
        self.r.setex(key, self.ttl, wp.SerializeToString())
```

3. 大模型侧调用  
```python
def query_weather(city: str, date: str) -> str:
    city_code = city_to_code[city]          # 映射表
    cache = WeatherCache("127.0.0.1")
    wp = cache.get(city_code, date)
    if wp is None:
        wp = call_cma_api(city_code, date)  # 中国气象局接口
        cache.set(city_code, date, wp)
    return f"{city}{date}天气{WeatherType.Name(wp.type)}，温度{wp.temp_x100/100}℃"
```

4. 并发安全增强（可选）  
```python
with redis.lock.Lock(cache.r, f"lock:weather:{city_code}:{date}", timeout=5):
    if cache.get(...) is None:
        ...
```

**关键点**：  
- 使用 `setex` **原子完成 set + TTL**；  
- Protobuf 序列化后**字节流直接存 Redis**，无需 base64；  
- 键里带**版本号 v1**，后续字段变更可**平滑升级**；  
- TTL 取**1.5 小时**既覆盖国内**气象局整点更新延迟**，又避免**雪崩**。

## 拓展思考
1. **大模型批量提问场景**：若用户一次性问“北京、上海、广州未来三天天气”，可**一次性 pipeline 批量查 Redis**，减少**RTT 三倍**；未命中城市再**并发回源**，整体 P99 延迟从 900 ms 降到 180 ms。  
2. **冷热分级**：把**当天天气**放 Redis，**历史 30 天**放**SSD 上的 Redis on Flash**，再老数据落**Hive + ORC**，通过**大模型插件路由层**自动切换，节省**60 % 内存成本**。  
3. **缓存穿透攻击**：国内常出现**伪造城市码 999999** 刷接口，可在**网关层**用**布隆过滤器**拦截，或**缓存空结果 300 s**，防止**大模型推理层**被拖垮。  
4. **TTL 动态调整**：结合**气象局更新推送**（Kafka 队列），收到**更新事件**后**主动删除对应键**，使下次查询**强制刷新**，实现**分钟级实时**而不缩短 TTL，避免**缓存雪崩**。  
5. **跨云多活**：若业务部署在**阿里云华北 + 华南**，可用**Redis Global Database** 做**跨地域主从**，Protobuf 字节流**无状态**，**无需考虑 JSON 字段大小写差异**，同步带宽节省 40 %。
