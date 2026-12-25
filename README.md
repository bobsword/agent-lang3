# AgentLang

AL 程序编译为 Python 3.12 源码。Agent 通过 `self.query` 请求一段 AL 代码，运行时会先在当前模块的类型环境下检查，再加载并执行。普通函数、类、异常和对象共享由 Python 承担。

## 跑通第一段程序

在项目根目录执行以下命令。示例使用 `std.llm.mock`，不需要模型账号。

```powershell
uv sync --locked
uv run al check examples/calculator.al
uv run al run examples/calculator.al
uv run al compile examples/calculator.al -o build/calculator.py
uv run python build/calculator.py
```

两次执行都会打印 `25`。可以打开生成的 `build/calculator.py`，查看 `Calculator.start` 的普通 Python 函数体，以及编译器为 Query 补充的参数类型和预期结果类型。

| 命令 | 行为 |
| --- | --- |
| `al check FILE` | 解析模块和依赖，检查名字与类型。不会执行模块初始化、`main` 或请求模型。 |
| `al compile FILE [-o FILE.py]` | 生成可执行的 Python 源码。默认与输入同目录同名，扩展名为 `.py`。目标文件会被覆盖。 |
| `al run FILE [--retries N] [--context-limit N]` | 编译并调用一次 `main()`。重试次数仅用于模型源码的编译失败，默认 0。上下文限制以序列化消息的字符数计，默认不设限。 |

生成文件依赖已安装的 `agentlang` 包和 Python 3.12。AL 依赖模块随生成文件嵌入。外部 Python 包需安装在同一环境，项目自带的 Python 模块需位于生成文件旁或 Python 搜索路径内。

## 离线示例

| 程序 | 预期行为 |
| --- | --- |
| [calculator.al](examples/calculator.al) | 两次调用复用 `square`，计算 3² + 4²。 |
| [failure.al](examples/failure.al) | 主体异常后读取失败历史，预算保持 100，后续调用复用声明并返回 16。 |
| [nested.al](examples/nested.al) | 父调用定义 `double`，子调用返回 42，再打印两次调用的 ID、父 ID 和状态。 |
| [schema.al](examples/schema.al) | 用 `json_schema[list[int]]()` 输出整数列表的 JSON Schema。 |
| [interop.al](examples/interop.al) | 直接调用 Python 的 `math.sqrt` 和 `json.dumps`。 |

`mock` 的一条响应就是一段 AL 片段。片段开头连续的函数、类、Agent 声明成功加载后，在本次 Session 内保留。随后执行的主体有 `self`、`prompt` 和 `params` 三个局部名字。普通局部变量不会从调用者自动传入。

## 在 Python 中使用

```python
from agentlang import Session
from agentlang.runtime import attempts

session = Session(root="examples", retries=1)
artifact = session.compile_file("examples/calculator.al")
module = session.load(artifact)
agent = module.Calculator()
assert agent.start(3) == 25
assert [a.status for a in attempts(agent)] == ["succeeded", "succeeded"]
```

`load` 只执行模块初始化。调用 `session.run_file(path)` 则会继续调用入口。每个 Session 按模块名缓存已加载的模块。要从头运行同一份程序，请新建一个 Session。`artifact.python` 是模块体，`session.emit(artifact)` 返回带运行时初始化代码的完整脚本。

## 接入模型

AL 端用 `from std.llm import model` 和 `model("模型名", provider="team")` 选择提供方。Python 宿主可以传入接收模型名和消息列表、返回 AL 源码字符串的函数。下面的提供方完全在本地运行。

```python
from agentlang import Session

def provider(name, messages):
    return "return params * 2"

session = Session(providers={"team": provider})
module = session.load_source("""
from std.llm import model
agent Worker:
    model = model("demo", provider="team")
    def start(self, n: int) -> int:
        return self.query("翻倍", n)
""")
assert module.Worker().start(21) == 42
```

CLI 和生成脚本通过 `Session.from_env` 读取进程环境变量。`AL_BASE_URL` 是受信任的兼容服务地址，需包含服务要求的路径前缀，例如 `/v1`。适配器追加 `/chat/completions`。`AL_PROVIDER` 默认为 `default`，`AL_API_KEY` 提供凭据。默认不会读入 `.env`。模型应只输出 AL 源码，不带 Markdown 围栏。

**执行边界**　模型生成的程序在宿主 Python 进程中运行，能够使用模块已导入的能力。类型检查不提供沙箱。接入外部模型前，请在独立、权限受限的环境中执行。请求会包含参数描述、可见签名和同一实例的既往尝试，避免传入敏感信息。失败后重试不会撤销先前对对象或外部资源的改动。

## 维护与验证

```powershell
uv run --locked python -m unittest discover -v
uv build --wheel
```

| 入口 | 负责内容 |
| --- | --- |
| [frontend.py](agentlang/frontend.py) · [checker.py](agentlang/checker.py) | AL 词法扩展、AST、静态类型分析、Python 代码生成与行号映射 |
| [session.py](agentlang/session.py) · [modules.py](agentlang/modules.py) | 模块加载、符号与类型登记、动态片段提交和标准库绑定 |
| [runtime.py](agentlang/runtime.py) · [llm.py](agentlang/llm.py) | Query、历史、消息构造、模型与离线响应 |
| [typesys.py](agentlang/typesys.py) | AL 类型身份、反射、Schema 和返回值校验 |

当前实现面向同步执行。循环导入会报告错误。Python 动态导出、复杂装饰器及缺少可靠签名的接口可能降级为 `Any`。静态检查不证明所有控制流路径的类型安全。设计依据见[语言规范](agentlang-specification.md)、[标准库规范](stdlib-specification.md)和[待确认事项](report.md)。
