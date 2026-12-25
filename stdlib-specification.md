# AgentLang 标准库与 Python 互操作规范

**草案 0.1 · uv · Python 3.12**

本文约定 AL 代码可以调用的接口、Python 宿主需要提供的行为，以及验证这些约定的方法。语法、作用域与动态声明提交规则见[语言规范](agentlang-specification.md)。文中接口是实现目标，示例可作为验收用例。

## 1. 依赖与模块

Python 后端使用项目根目录的 `pyproject.toml` 声明依赖，`.python-version` 选择 3.12，`uv.lock` 固定解析结果。工作目录为项目根目录。

```powershell
uv sync --locked
uv run --locked python --version
uv lock --check
```

新增 Python 依赖使用 `uv add 包名`，开发依赖用 `uv add --dev 包名`，一并提交项目配置和锁文件。依赖由宿主环境管理。编译模型生成的片段时不自动安装包。项目维护流程参见 [uv 项目同步与锁定](https://docs.astral.sh/uv/concepts/projects/sync/)。

### 1.1 名称空间

| 来源 | 导入方式 | 约定 |
| --- | --- | --- |
| 预置环境 | 无需导入 | 普通常用类型、函数、异常和 Agent 原语 |
| AL 标准库 | `from std.reflect import json_schema` | `std` 保留给标准库，可由 AL 或 Python 实现 |
| 项目 AL 模块 | `from tools.text import clean` | 按项目搜索路径查找 `tools/text.al` 或 `tools/text/__init__.al` |
| Python 模块 | `import math` | 从 uv 选中的 Python 环境加载标准库、项目 Python 模块和第三方包 |

`std.*` 仅在 AL 标准库查找。其他路径先检查项目 AL 模块，再按 Python 导入规则查找。包的公开接口遵循定义语言的导出规则。`from ... import *` 使用 AL 的公开名字，或 Python 的 `__all__` 及其默认导出规则。`as` 绑定本地别名。`import a.b` 绑定 `a`，`import a.b as b` 绑定子模块。

### 1.2 两个阶段

编译时读取 AL 声明、标准库接口以及可获得的 Python 类型存根或源码标注，不为获取签名执行用户模块。没有可靠签名的 Python 符号按 `Any` 处理。路径已知不存在时给出导入诊断。动态导出的名字无法静态确定时，把最终查找交给运行时。

运行时在第一次加载时初始化模块。AL 模块在 Session 中按逻辑模块名缓存，Python 模块遵循 Python 自身的导入缓存。同一进程内新建 Session 不会自动清空第三方 Python 模块的状态。`from m import x` 绑定导入时取得的对象。后续 `m.x` 重新绑定不会重写先前导入的局部名字。

## 2. 预置环境

普通操作直接沿用 Python 3.12 的参数、返回值和异常行为。下表列出核心集合，容器和字符串直接支持对应 Python 对象的方法。

| 分类 | 名称 |
| --- | --- |
| 常量与类型 | `True`、`False`、`None`、`bool`、`int`、`float`、`str`、`list`、`dict`、`tuple`、`number`、`Any` |
| 数值与序列 | `abs`、`min`、`max`、`sum`、`round`、`len`、`range`、`enumerate`、`zip`、`sorted`、`all`、`any` |
| 基础操作 | `print`、`repr`、`isinstance`、`type` |
| 异常 | `Exception`、`ValueError`、`TypeError`、`RuntimeError`、`KeyError`、`IndexError`、`AttributeError`、`ImportError`、`ZeroDivisionError` |
| Agent | `Model`、`self.query`（仅在 Agent 上提供） |

`number` 与 `Any` 用于标注。`type(value)` 按 Python 返回对象的实际类。需要 AL 的逻辑类型信息时使用 `std.reflect`。`len` 返回 `int`，`range` 返回可迭代的 Python 范围对象。`list(xs)` 和 `dict(d)` 仅显式创建浅拷贝，跨库调用本身不复制对象。

## 3. std.llm

这个模块负责选择模型和构造离线测试用的模型。`self.query` 的编译、声明登记、执行和重试由 AL 运行时负责。

| 接口 | 行为 |
| --- | --- |
| `model(name: str, provider: str = "default") -> Model` | 引用宿主配置的提供方和模型。构造时不发请求。首次请求时无法找到提供方则抛出 `ModelError`。 |
| `mock(responses: list[str], name: str = "mock") -> Model` | 每次模型请求按顺序取一段 AL 源码。无剩余响应时抛出 `ModelError`，不自动回绕。 |

`Model` 是模型配置的 AL 类型。Agent 的 `model` 提供调用时使用的配置，不另外定义自动换模、保存或恢复机制。与其他 Python 对象一样，将同一个模拟模型赋给两个实例会共享其消费位置。要独立脚本就分别调用 `mock`。真实模型的凭据和连接由宿主提供，模型配置的提示描述只包含模型名与提供方。

```al
from std.llm import model as select_model

agent Translator:
    model = select_model("translator", provider="team")

    def start(self, text: str) -> str:
        return self.query("把参数译成中文", text)
```

`team` 和 `translator` 是示例配置名。运行时将本次上下文传给提供方，提供方返回 AL 源码字符串。提供方可以自行适配消息格式。即使响应来自 `mock`，也必须走同一条解析、检查和加载路径。

## 4. std.reflect

### 4.1 反射接口

以下 `TypeId` 表示由编译器和运行时共同使用的规范字符串。`TypeInfo` 描述 AL 语言类型。声明身份、泛型参数和联合类型的规范化见[语言规范第 5 节](agentlang-specification.md)。

| 接口 | 结果 |
| --- | --- |
| `type_id[T]() -> TypeId` | 返回规范化后的 AL 类型 ID，同一类型与其透明别名得到相同 ID |
| `describe[T]() -> TypeInfo` | 返回已解析的静态类型描述 |
| `lookup(id: TypeId) -> TypeInfo` | 在当前 Session 的类型表查找，缺失时抛出 `KeyError` |
| `type_of(value: Any) -> TypeInfo` | 查询对象实际对应的 AL 类型，未知外部对象返回 `Any` 描述 |
| `json_schema[T]() -> dict[str, Any]` | 为类型 `T` 生成可序列化的 JSON Schema 字典 |

`TypeInfo` 提供 `id`、`name`、`kind`、`args`、`fields`、`methods` 和可选 `doc`。`args` 为有序类型 ID 列表，`fields` 按名称映射到字段类型 ID，`methods` 按名称映射到 AL 签名。可见性遵循调用模块。反射返回的描述和 Schema 是数据，修改结果不应改变编译环境。

`type_of` 不根据列表中恰好出现的值猜测泛型参数。没有可恢复类型参数的普通 Python 列表按 `list[Any]` 描述。需要 `list[int]` 的精确描述时应使用 `describe[list[int]]()`。运行时对 Query 实际返回的容器按期望类型检查内容，保留原对象。

### 4.2 Schema 映射

| AL 类型 | JSON Schema 的主要字段 |
| --- | --- |
| `None`、`bool`、`int`、`float`、`str` | `type` 对应 `null`、`boolean`、`integer`、`number`、`string` |
| `Any` | 空 Schema `{}` |
| `list[T]` | `type: array`，`items` 为 `T` 的 Schema |
| 定长元组 | `prefixItems` 按位置排列，长度上下界均为元组长度 |
| `dict[str, V]` | `type: object`，`additionalProperties` 为 `V` 的 Schema |
| `A \| B` | `anyOf` 中放入各分支 |
| AL 对象 | 用 `properties` 描述已声明的实例数据字段，明确需要提供的字段放入 `required`。方法、类属性不作为实例数据字段。递归使用 `$defs` 和 `$ref`。 |

可空表示值允许为 `None`，不自动让字段缺省。声明为实例字段且没有可用默认值的字段进入 `required`。类型文档可以作为 `description`。不能无损表达的类型，如任意键字典、可调用对象或未知宿主资源，在相应位置输出 `{}`，并在提示中保留 AL 类型名。

```al
from std.reflect import json_schema

def main() -> None:
    print(json_schema[list[int]]())
```

预期结构如下，键顺序不影响含义。

```json
{"type": "array", "items": {"type": "integer"}}
```

Schema 用于向模型解释形状。AL 编译器与运行时负责类型判断。JSON 和 Python 的值域存在差异，例如 Python 中 `bool` 是 `int` 的子类型，JSON 中布尔与整数分开表达。

## 5. std.history

### 5.1 执行记录

`from std.history import attempts` 引入 `attempts(agent) -> list[Attempt]`。返回按尝试开始顺序排列的当前快照。调用者修改快照不会改写原记录。历史属于实例，外层尝试可在子调用结束后才完成。快照允许保留尚在运行中的记录。

| 字段 | 含义 |
| --- | --- |
| `query_id`、`parent_id` | 本次调用和父调用的标识，根调用的父标识为 `None` |
| `attempt` | 从 1 开始。同一调用重试时递增 |
| `prompt`、`params_summary` | 任务文本和请求时取得的参数摘要 |
| `source` | 模型原始输出。未收到输出时为 `None` |
| `status` | `running`、`succeeded` 或 `failed` |
| `stage` | 当前阶段或最后到达的阶段，如 `compile`、`load`、`execute`、`result` |
| `error`、`result_summary` | 错误诊断或成功结果摘要，尚无内容时为 `None` |

运行时在发请求前记入尝试，收到响应时保存原文，结束时记录结果。记录摘要使用当时的表示，后续对象修改不追溯改变历史。失败必须在重试或上抛之前记入。历史默认保留至实例生命周期结束，跨进程持久化由宿主另行选择。

### 5.2 构造 LLM Context（暂定）

每次尝试按下列顺序构造消息视图。宿主可适配提供方的消息角色，须保留任务与错误归属。

1. 系统说明包含 AL 语法摘要、仅返回 AL 片段的要求、当前可用声明与签名、预期返回类型。
2. 按事件实际发生顺序加入已发生的历史，包括父任务、已完成的兄弟调用和早先失败的尝试。保留调用标识，区分请求、模型输出与运行时诊断。不能把尚未完成的父调用标为成功。
3. 加入当前任务及 `params` 的类型、可用的 Schema 和值描述。当前请求只出现一次。不可序列化的对象可使用类型与可见成员说明，执行时仍传原对象。

第一版默认使用完整历史。若无法容纳当前请求，抛出 `ContextLimitError` 并记录原因，避免无提示地丢弃历史。后续可增加按任务筛选或摘要策略，保持原始记录和 Session 声明不变。

## 6. std.errors 与异常边界

从 `std.errors` 导入以下异常。`QueryError` 继承 Python 的 `Exception`，其余各项继承 `QueryError`。可通过 `stage`、`query_id`、`attempt` 和错误文本定位本次失败。

| 异常 | 使用场景 |
| --- | --- |
| `ModelError` | 提供方配置、调用或模拟响应耗尽 |
| `ContextLimitError` | 请求超过可用上下文 |
| `QueryCompileError` | 模型源码解析、名称、类型或代码生成失败 |
| `QueryLoadError` | 声明加载失败，包括初始化表达式抛错。保留原异常为原因 |
| `QueryResultError` | 实际返回值与期望类型不符 |

主体执行抛出的 Python 或 AL 业务异常按原类型传播。例如 `raise ValueError("B failed")` 可以由调用者用 `except ValueError` 捕获。错误的阶段和上下文另记入历史。调用者不必解包通用异常。默认不自动重放有副作用的代码。

## 7. Python 互操作

```al
from math import sqrt
import json

def main() -> None:
    values = [9, 16]
    print(sqrt(values[0]))
    print(json.dumps(values))
```

预期依次打印 `3.0` 和 `[9, 16]`。常见 IO、JSON、字符串、数学和集合操作可直接使用 Python 提供的接口。首版不再为这些操作维护另一组同义函数。

- 标量、容器、函数、类和实例直接传递。Python 函数对可变参数的修改立即可见。只有显式调用序列化或复制函数才发生相应转换。
- Python 提供的签名用于静态检查。标注不保证外部实现一定返回该类型。跨越有确定预期类型的 Query 返回边界时执行结果检查。
- 普通模块和 Query 对已经导入的名字采用同样的可见性。运行时不额外引入 `query_visible` 开关或通用对象代理。模块访问权限由实际部署环境决定。
- AL 函数作为 Python 回调时保留定义模块的绑定，普通闭包按 Python 语义保存捕获的变量。Python 传回的对象保留其身份和异常行为。

## 8. 离线验收示例

以下示例不需要网络或真实模型。两个调用由同一个 Agent 实例发起。

```al
from std.llm import mock
from std.history import attempts

agent Calculator:
    model = mock([
        "def square(x: int) -> int:\n    return x * x\nraise ValueError('B failed')",
        "return square(params)"
    ])

    def start(self) -> int:
        budget = 100
        try:
            ignored: int = self.query("B，登记后抛错")
        except ValueError:
            print(attempts(self)[0].status)
        result: int = self.query("C，复用 square", 4)
        print(budget)
        return result

def main() -> None:
    print(Calculator().start())
```

预期依次打印 `failed`、`100`、`16`。第一次失败发生在主体执行阶段，已登记的 `square` 留在 Session 中。将首次输出的末行替换为 `return budget` 时，预期改为 `QueryCompileError`。此时不会登记 `square`，原有的 `except ValueError` 也不会捕获编译错误。
