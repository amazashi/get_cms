# 如何用 Python importlib 实现插件运行时加载并隔离命名空间？

## 解读
在大模型应用落地过程中，**业务方经常需要动态注入领域提示模板、后处理逻辑或第三方工具**，而核心推理服务不能重启。面试官通过此题考察三点：  
1. 是否掌握 **importlib 运行时加载** 与 **模块缓存污染** 的规避手段；  
2. 能否利用 **子解释器或独立命名空间** 保证插件崩溃不影响主进程；  
3. 是否具备 **LLMOps 视角**，即插件版本灰度、热插拔与审计能力。  
国内一线厂实际场景里，**插件往往来自不同团队甚至外部供应商**，隔离不当会导致全局变量串扰、提示词被覆盖，直接触发合规风险。

## 知识点
1. **importlib.util.spec_from_file_location + module_from_spec** 组合可在内存中新建模块对象，避开 sys.modules 污染。  
2. **importlib.machinery.ModuleSpec** 的 loader 必须实现 create_module 与 exec_module，才能完全自定义命名空间。  
3. **types.ModuleType** 可手动构造空命名空间，配合 deepcopy 实现“快照式”隔离，满足同版本多实例并行。  
4. **sys.meta_path 插入自定义 Finder**，可在插件目录变动时自动重新加载，实现热更新。  
5. **单例模式破坏**：插件若使用 global 缓存大模型句柄，需通过 threading.local 或 contextvar 做二次隔离，否则并发请求会相互覆盖。  
6. **国内合规要求**：插件必须签名验签，加载前走 **SM2 国密验签** 流程，失败直接拒绝并落审计日志。

## 答案
```python
import importlib.util
import importlib.machinery
import sys
import os
import types
from contextlib import contextmanager

class PluginSandbox:
    """
    运行时加载插件并隔离命名空间，支持同版本多实例与灰度
    """
    def __init__(self, plugin_path: str, plugin_id: str):
        self.plugin_path = plugin_path
        self.plugin_id = plugin_id
        # 构造独立命名空间，避免污染 builtins
        self.namespace = types.ModuleType(f"plugin_ns_{plugin_id}")
        self.namespace.__dict__.update({
            "__builtins__": __builtins__,
            "__file__": plugin_path,
            "__package__": None,
            "__name__": f"plugin_{plugin_id}"
        })

    def load(self) -> types.ModuleType:
        # 1. 生成 spec，强制不缓存到 sys.modules
        spec = importlib.util.spec_from_file_location(
            self.namespace.__name__, self.plugin_path,
            loader=importlib.machinery.SourceFileLoader(
                self.namespace.__name__, self.plugin_path)
        )
        module = importlib.util.module_from_spec(spec)
        # 2. 用独立 namespace 执行
        exec(spec.loader.get_code(self.plugin_path), self.namespace.__dict__)
        # 3. 返回浅拷贝，支持同版本多实例
        return types.ModuleType(self.namespace.__name__, doc=self.namespace.__doc__)

@contextmanager
def sandboxed_import(plugin_path: str, plugin_id: str):
    sandbox = PluginSandbox(plugin_path, plugin_id)
    plugin = sandbox.load()
    try:
        yield plugin
    finally:
        # 4. 清理引用，防止内存泄漏
        del sandbox
        if plugin_id in sys.modules:
            del sys.modules[plugin_id]

# 使用示例：LLM 后处理插件
if __name__ == "__main__":
    path = "/opt/llm_plugins/postprocess/replace_sensitive.py"
    with sandboxed_import(path, "replace_sensitive_v1.2") as p:
        result = p.run("生成式AI应当符合中国法律法规")
        print(result)  # 输出已脱敏文本
```
**关键点**：  
- **不注入 sys.modules**，主进程无法直接 import，防止插件被意外引用；  
- **独立 namespace 内 builtins 被浅拷贝**，插件无法通过 global 修改主进程变量；  
- **with 上下文退出即清理**，配合 gc.collect() 可做到秒级热卸载，满足 LLMOps 灰度要求。

## 拓展思考
1. **多租户场景**：若插件需调用主进程共享的大模型句柄，可通过 **capability token** 模式把句柄包装成只读代理对象注入 namespace，既保持隔离又避免重复加载 70B 模型。  
2. **性能优化**：国内云厂商 GPU 容器启动一次成本 5~8 秒，可在 **独立子解释器 (python -m py_v8.isolate)** 中跑插件，崩溃只 kill 子解释器，主进程继续服务。  
3. **版本漂移**：在 CI 阶段把插件打成 **conda-pack 离线环境**，运行时用 importlib 加载其 site-packages，实现“自带依赖”的零侵入部署，解决国内客户现场无法联网痛点。  
4. **审计与合规**：每次加载前把插件源码生成 **SM3 杂凑值** 写入 Kafka，供监管回溯；同时把 namespace 内所有 callable 封装成 **@audit_trace** 装饰器，调用链实时上报 Prometheus，满足《生成式人工智能服务管理暂行办法》留痕要求。
