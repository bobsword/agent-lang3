# AgentLang 编译器原理与工程实现

AgentLang 是一个以 Python 3.12 为目标平台的**源到源编译器**。它把 AL 源码转换成 Python 源码，由 CPython 编译为字节码并执行。AgentLang 自己负责语言扩展、名称解析、类型检查、代码改写和动态模块加载。

理解这套编译器的关键在于两次编译之间的联系。第一次编译用户编写的模块，确定每个已识别的 `query` 调用需要什么类型的结果。第二次发生在运行期间，编译器利用已有模块的符号表和调用点的类型信息，检查并编译模型返回的 AL 代码。

本文以 [calculator.al](examples/calculator.al) 为贯穿示例，按当前仓库的实现介绍各阶段。代码节选会省略无关字段或调整排版。

## 1. 编译流水线

```mermaid
flowchart TD
    A["AL 模块"] --> B["分词与声明改写"]
    B --> C["Python 语法解析与 AL 约束检查"]
    C --> D{"编译单元"}
    D -->|模块| E["解析依赖并提取接口"]
    D -->|动态片段| F["复用模块符号表并构造入口签名"]
    E --> G["收集声明、解析名称、检查类型"]
    F --> G
    G --> H["改写 AST 并生成 Python 源码"]
    H --> I["Artifact 编译产物"]
    I --> J["导出 Python 文件"]
    I --> K["加载并执行模块或片段"]
    K -->|调用 query| L["模型生成 AL 片段"]
    L --> B
```

编译驱动位于 [cli.py](agentlang/cli.py)，主要调度逻辑位于 [Session](agentlang/session.py#L34)。三个命令共享前端和语义检查器。

| 命令 | 工作范围 |
|---|---|
| `al check main.al` | 完成检查、Python 代码生成和编译验证，不执行 AL 模块初始化 |
| `al compile main.al -o main.py` | 导出带运行时初始化代码和已编译 AL 依赖的 Python 文件 |
| `al run main.al` | 在当前会话加载模块并调用 `main()` |

导出的文件仍依赖 Python 3.12 和 `agentlang` 运行时。使用项目虚拟环境时，也可以用 `python -m agentlang` 代替 `al`。

## 2. 先看一次真实的编译

[计算器示例](examples/calculator.al) 使用模拟模型，两次返回预先写好的 AL 片段，因此可以离线运行。

```python
from std.llm import mock

agent Calculator:
    model = mock([
        "def square(x: int) -> int:\n    return x * x\nreturn square(params)",
        "return square(params)"
    ])

    def start(self, n: int) -> int:
        a: int = self.query("定义平方函数并计算", n)
        b: int = self.query("复用平方函数", n + 1)
        return a + b

def main() -> None:
    print(Calculator().start(3))
```

可以直接查看编译产物中的 Python 源码及行号映射。

```python
from agentlang import Session

session = Session("examples")
artifact = session.compile_file("examples/calculator.al")
print(artifact.python)
print(artifact.locations)
```

生成代码的关键部分如下，省略了模型初始化和 `main`。

```python
_al_import('std.llm', [('mock', None)])

@_al_register_class
class Calculator(_al_agent):
    def start(self, n: int) -> int:
        a: int = self.query(
            '定义平方函数并计算', n, _al_expected='int', _al_params='int'
        )
        b: int = self.query(
            '复用平方函数', n + 1, _al_expected='int', _al_params='int'
        )
        return a + b
```

这里有三处变化。导入语句交给会话处理，Agent 声明变成带注册装饰器的 Python 类，两个调用都多出了参数类型和期望返回类型。运行时会用这些信息检查模型生成的程序。

在项目根目录运行以下命令，输出为 `25`。

```shell
python -m agentlang run examples/calculator.al
```

第一次调用定义并执行 `square(3)`，得到 9。第二次调用只返回一行 `return square(params)`，却能直接计算 `square(4)`，得到 16。第 9 节将解释这个函数如何跨调用保留下来。

## 3. 前端如何识别 AL 语法

### 3.1 词法分析与声明改写

[frontend.parse](agentlang/frontend.py#L30) 调用 Python 的 `tokenize.generate_tokens`。每个 Token 都带有类别、文本和源位置。缩进、续行、注释和字符串边界由 Python 词法器识别。

AL 在这条 Token 流上识别声明开头的 `private`、`public` 和 `agent`。以这段代码为例：

```python
private agent Calculator:
    message = "agent Calculator:"
```

前端记录声明所在行的可见性和 Agent 身份，移除修饰符，把声明中的 `agent` 改成 `class`。字符串中的内容保持原样。改写后交给 Python 解析的代码如下。

```python
class Calculator:
    message = "agent Calculator:"
```

这种技术称为**基于 Token 的源码重写**。它利用少量上下文判断扩展关键字的含义，避免对整个文件做无差别字符串替换。`agent` 与 `class` 等长，替换本身保留列位置，但移除可见性修饰符会改变该行后续字符的列位置。

### 3.2 语法分析与约束检查

前端使用 `ast.parse` 进入 CPython 的 PEG 语法分析器。运算符优先级、结合性和嵌套语句结构由 Python 文法决定。例如 `x = a + b * 3` 对应的简化抽象语法树如下。

```text
Assign
├── Name(x)
└── BinOp(+)
    ├── Name(a)
    └── BinOp(*)
        ├── Name(b)
        └── Constant(3)
```

得到 AST 后，前端用 `ast.walk` 遍历节点，恢复 `is_agent`、`private` 等属性，并检查 AL 的语法限制。

- 普通模块顶层只接受导入和声明。
- 类不能指定 Python 基类，类和函数不能使用用户装饰器。
- 动态片段不能导入模块，普通模块的导入必须位于顶层。
- 禁止 `lambda`、`yield`、`match`、推导式和增强赋值等结构。
- 保留 `_al_` 前缀，避免用户声明与编译器注入的名称冲突。

这种做法把语言扩展分成解析前改写和解析后检查两步。工程成本较低，代价是 AL 需要跟踪 Python 文法和 AST 结构的版本变化。

### 3.3 中间表示

当前编译器直接把扩展后的 Python AST 当作高级中间表示（IR）。类型检查器在树外维护符号表和表达式类型缓存，也会在检查过程中改写部分节点。后端继续处理同一棵树。

| 表示 | 承载的信息 |
|---|---|
| Python AST 与附加属性 | 程序结构、Agent 身份、可见性 |
| 符号表 | 声明类别、函数签名、字段、方法、类型参数 |
| 类型字符串 | 例如 `int`、`main.User`、`dict[str,list[int]]` |
| `Checker.inferred` | 表达式节点对应的推断类型 |
| `Artifact` | 源码、目标代码、接口、声明及位置映射 |

这条流水线没有独立的三地址码、控制流图（CFG）或静态单赋值形式（SSA）。理解这一点有助于判断哪些分析可以直接在语法树上完成，哪些需要更丰富的程序表示。

## 4. 模块接口、符号表与名称解析

### 4.1 先解析接口，再加载实现

[Session._interface](agentlang/session.py#L63) 和 [modules.py](agentlang/modules.py#L106) 将不同来源的模块统一表示为可查询的符号接口。

| 模块来源 | 编译期怎样获取接口 | 运行期怎样加载 |
|---|---|---|
| AL 文件 | 递归编译依赖，过滤私有声明 | 从缓存的编译产物加载 |
| `std.*` 标准库 | 查询预定义的 `STD` 签名 | 取得当前会话的标准库对象 |
| Python 模块 | 查找类型存根或解析源码，信息不足时允许动态成员 | 通过 Python 导入机制取得模块 |

解析 AL 依赖时，`_resolving` 保存当前递归路径上的模块。如果遇到 `A → B → C → A`，第二次进入 A 时就能报告循环导入。这相当于深度优先遍历中的路径检测。

会话分别保存已编译产物 `artifacts`、已加载实例 `modules` 和当前符号环境 `symbols`。这种分离使检查命令可以利用依赖的接口，而无需执行 AL 模块初始化。

### 4.2 多遍声明收集

[Checker.check](agentlang/checker.py#L208) 先扫描类型参数、类名和泛型参数数量，再预登记模块变量，收集函数签名和类成员，最后逐条检查语句和函数体。

```python
def first() -> int:
    return second()

def second() -> int:
    return 42
```

检查 `first` 的函数体时，符号表里已有 `second` 的签名，因此可以验证调用及返回类型。这是多遍分析支持前向引用的典型例子。运行时的模块初始化仍遵循生成代码的执行顺序。

### 4.3 词法作用域与局部变量

[Checker.function](agentlang/checker.py#L264) 进入函数时压入局部符号表，离开时弹出。[lookup](agentlang/checker.py#L70) 结合当前作用域、外层声明、导入和内建符号解析名称。

[local_names](agentlang/checker.py#L785) 还会预扫描函数中的绑定，结合 `global` 和 `nonlocal` 声明，把尚未初始化的局部名称提前登记。例如：

```python
x = 10

def test() -> int:
    print(x)
    x = 20
    return x
```

函数中的赋值使 `x` 成为局部变量。预扫描让检查器有机会在处理 `print(x)` 时就发现它尚未初始化。跨分支的初始化情况还需要进一步的控制流分析。

## 5. 静态类型检查与泛型

### 5.1 类型表示与兼容性

[typesys.py](agentlang/typesys.py#L9) 用字符串编码类型，并提供四个基础操作。

| 操作 | 用途 |
|---|---|
| `split_type` | 分解外层类型构造器和参数，保留嵌套结构 |
| `union_of` | 组合联合类型 |
| `substitute` | 按照绑定替换类型参数 |
| `compatible` | 判断实际类型能否用于期望类型的位置 |

例如 `dict[str,list[int]]` 可以拆成 `dict` 和两个参数 `str`、`list[int]`。用户类用 `main.User` 这样的模块限定名表示。类型信息不足时，检查器允许用 `Any` 继续分析，因此静态检查能提供的保证也会相应减弱。

字符串表示便于序列化、跨阶段传递和生成模型提示词。随着类型规则增加，反复解析和规范化字符串会逐渐成为维护成本。

### 5.2 双向传递类型信息

[Checker.statement](agentlang/checker.py#L358) 和 [Checker.expr](agentlang/checker.py#L434) 体现了双向类型检查的两个方向。

| 方向 | 示例 | 信息流 |
|---|---|---|
| 自底向上综合类型 | `n + 1` | 从两个操作数推导表达式类型 |
| 自顶向下传递期望 | `a: int = self.query(...)` | 从变量注解取得调用的期望返回类型 |

计算器的第二个调用同时使用两个方向。左侧的 `b: int` 决定 `_al_expected`，右侧的 `n + 1` 决定 `_al_params`。这两个类型在本例中恰好相同，但它们来源不同。例如把字符串转换为整数的 Query 可以接收 `str` 并期望返回 `int`。

函数返回类型和已知形参类型也能向内部表达式传递期望。缺少上下文时，默认期望通常是 `Any`。检查器按 AST 节点缓存推断结果，既减少重复分析，也避免同一个调用被注入两次隐藏参数。

### 5.3 泛型推断与运行时类型传递

考虑泛型函数：

```python
def identity[T](x: T) -> T:
    return x

value = identity(100)
```

[Checker.call](agentlang/checker.py#L591) 将形参类型 `T` 与实参类型 `int` 交给 [infer_bindings](agentlang/checker.py#L805)，得到绑定 `T → int`。随后通过类型替换得出返回类型 `int`。显式提供的类型参数也会参与绑定。

对于这类泛型函数，编译器会增加仅限关键字的隐藏参数 `_al_types`，调用点相当于：

```python
identity(100, _al_types={"T": "int"})
```

这是**类型参数传递**。多个类型实例共享同一份函数实现，函数体中的 Query 和反射操作仍可使用具体绑定。当前推断以调用点的结构匹配为主，没有实现全程序约束求解。

## 6. 控制流分析

[terminates](agentlang/checker.py#L705) 递归判断语句序列是否必然终止，用于发现函数可能隐式返回 `None` 的情况。

```python
def abs_value(x: int) -> int:
    if x > 0:
        return x
```

当 `x <= 0` 时，执行会到达函数末尾。检查器将这条路径可能产生的 `None` 与声明的 `int` 比较，从而发现返回类型问题。

该分析识别 `return`、`raise`、两个分支都终止的 `if`，以及部分 `try/except/finally` 结构。它直接利用 AST 的嵌套关系。对于循环退出、复杂异常路径和分支合流后的变量状态，当前实现缺少完整的路径分析。

## 7. 语义降级与目标代码生成

**语义降级（Lowering）**是把 AL 的高级构造转换成 Python 能直接执行的结构。当前实现分两处进行。

| AL 构造 | 生成的 Python 结构 | 改写位置 |
|---|---|---|
| 已识别的 Agent `query` 调用 | 增加 `_al_expected` 和 `_al_params` | [Checker.call](agentlang/checker.py#L591) |
| 泛型函数及其调用 | 增加 `_al_types` 参数和绑定字典 | [Checker.function](agentlang/checker.py#L312)、[Checker.call](agentlang/checker.py#L692) |
| 类型反射调用 | 将类型实参转换成运行时参数 | [Checker.call](agentlang/checker.py#L624) |
| `agent` 声明 | 继承会话注入的 `_al_agent` | [generate](agentlang/frontend.py#L169) |
| 普通模块的顶层类 | 增加 `@_al_register_class` | [generate](agentlang/frontend.py#L169) |
| 模块导入 | 调用 `_al_import` | [generate](agentlang/frontend.py#L169) |

调用改写依赖类型检查的结果。例如只有接收者被解析为 Agent 类型时，编译器才会按内建 Query 语义处理同名方法。这样可以避免误改其他对象的 `query`。

改写结束后，后端调用 `ast.fix_missing_locations` 补齐新节点的位置，再用 `ast.unparse` 生成 Python 源码。最后通过 `compile(..., "exec")` 验证结果。字节码生成、栈帧、对象管理、异常传播和垃圾回收由 Python 平台承担。

## 8. 编译产物、调试信息与加载

### 8.1 编译单元

[Artifact](agentlang/frontend.py#L12) 保存一个模块或动态片段的编译结果。

| 字段 | 含义 |
|---|---|
| `name`、`filename` | 模块身份和诊断文件名 |
| `source`、`python` | 原始 AL 源码和生成的 Python 源码 |
| `symbols` | 编译期接口和类型信息 |
| `private`、`declarations` | 私有名称和当前编译单元声明的名称 |
| `locations` | 生成代码行号到 AL 语句行号的映射 |

### 8.2 源码映射

生成的装饰器和重新排版会改变行号。后端重新解析生成的 Python，分别遍历改写前后对应的语句节点，按顺序配对，建立行号映射。[CLI](agentlang/cli.py) 在报告执行异常时用它定位 AL 源码。

这种方法依赖两次遍历得到相同的语句结构。映射粒度以语句行为主，无法完整表达多行表达式中的精确列范围。若将来引入大规模语句重排，一个更稳健的做法是在每次改写时显式记录节点来源。

### 8.3 运行时绑定

[Session.attach](agentlang/session.py#L179) 向模块命名空间注入 `_al_agent`、`_al_import`、`_al_register_class` 和 `_al_specialize` 等名称。这些名称和调用签名共同构成生成代码与运行时之间的接口约定。

[Session.load](agentlang/session.py#L221) 创建 Python 模块对象，绑定运行时接口，再由 [_execute](agentlang/session.py#L23) 使用延迟注解标志编译并执行 Python 源码。加载完成后，会话登记实际的 Python 类对象，供后续反射和类型验证使用。

## 9. Query 如何触发第二次编译

### 9.1 运行时编译流程

[Agent.query](agentlang/runtime.py#L56) 把调用点的类型、当前模块的声明、参数摘要和历史上下文交给模型。模型返回 AL 源码，运行时再调用与普通模块共享的编译流水线。

```mermaid
sequenceDiagram
    participant P as AL 程序
    participant R as Agent 运行时
    participant M as 模型
    participant S as Session
    P->>R: query(prompt, params, 类型信息)
    R->>S: 获取模块声明与参数 Schema
    S-->>R: 当前可用接口
    R->>M: 提交上下文和类型要求
    M-->>R: AL 源码片段
    R->>S: compile_fragment()
    S-->>R: 经静态检查的 Artifact
    R->>S: load_fragment()
    S-->>R: 临时入口函数
    R->>R: 执行入口并验证返回值
    R-->>P: 返回结果
```

这里的运行时编译由程序显式调用触发，目的是执行新生成的程序。它没有传统优化型 JIT 的热点检测、机器码特化或去优化机制。

### 9.2 合成入口函数

第一次计算平方时，模拟模型返回以下片段。

```python
def square(x: int) -> int:
    return x * x

return square(params)
```

[片段解析逻辑](agentlang/frontend.py#L136) 保留开头连续的函数、类和 Agent 声明，将其余语句包装为临时入口。转换后的结构相当于：

```python
def square(x: int) -> int:
    return x * x

def _al_entry(self, prompt, params):
    return square(params)
```

[compile_fragment](agentlang/session.py#L94) 传入当前模块的符号环境。[Checker.check](agentlang/checker.py#L233) 为入口构造签名。本例中 `self` 是当前 Calculator 实例，`prompt` 为 `str`，`params` 为 `int`，期望返回 `int`。如果片段直接返回字符串字面量，检查器可以在执行前报告错误。

临时入口只能通过约定的参数和可见的模块环境取得数据，无法直接捕获调用者的局部变量。前置声明则进入模块命名空间，因此后续 Query 可以引用 `square`。

### 9.3 动态声明何时生效

[load_fragment](agentlang/session.py#L242) 先检测已有声明和正在加载的名称冲突，再预留新名称。它在原模块的全局字典中执行声明，取出并移除临时入口，注册类型，最后更新模块符号表和公开名称。此后运行时才调用入口函数。

| 失败阶段 | 对新声明的影响 |
|---|---|
| 编译失败 | 尚未加载声明，可按配置重试编译失败的 Query |
| 加载失败 | 清理临时入口，尝试恢复涉及的名称绑定 |
| 入口执行失败 | 已成功加载的声明保留 |
| 返回值验证失败 | 已成功加载的声明保留 |

这个提交边界可以解释第一次计算完成后 `square` 为什么仍然可见。它还意味着加载回滚只覆盖受管理的声明状态，无法撤销任意对象修改、文件写入或外部调用。生成代码最终通过 Python 的 `exec` 执行，语法限制和类型检查不能提供进程级隔离。

## 10. 运行时类型系统与反射

[TypeRegistry](agentlang/typesys.py#L106) 将静态类型描述与实际 Python 类对象联系起来。静态类型检查主要回答“这段程序能否产生所需类型”，运行时验证则检查“这次执行实际返回了什么”。

| 接口 | 用途 |
|---|---|
| `register` | 登记类型元数据及对应的 Python 类型 |
| `type_id`、`lookup` | 生成类型标识并按标识查询 |
| `describe`、`type_of` | 查询类型描述和具体值的类型 |
| `json_schema` | 将类型转换为可用于模型上下文的结构描述 |
| `conforms` | 检查实际值是否符合预期类型 |

当片段调用 Python 外部函数时，静态分析有时只能得到 `Any`。Query 返回前再检查实际值，可以发现一部分静态阶段无法判断的错误。检查力度仍取决于声明的期望类型，期望为 `Any` 时约束较弱。

## 11. 现有优化与工程取舍

当前优化主要围绕重复分析和重复加载展开。表达式缓存避免重复推断和改写，模块缓存复用同一会话中的编译产物和实例，动态声明持久化让后续片段直接调用已有实现。其中，声明持久化还属于语言可观察的行为，不能随意删除或重排。

AL 层没有独立的常量传播、公共子表达式消除、死代码消除、函数内联或寄存器分配阶段。若要继续演进，可以按实际问题选择技术。

| 当前问题 | 可引入的技术 | 预期收益 |
|---|---|---|
| 分支合流后的变量状态不够精确 | CFG、确定赋值分析、数据流迭代 | 更准确地发现未初始化变量和遗漏返回 |
| 语义检查过程直接修改 AST | 单独的类型标注阶段和降级阶段 | 减少检查顺序对代码生成的影响 |
| 复杂类型反复解析字符串 | 结构化类型表示和规范化 | 简化泛型替换、比较及诊断 |
| 模块修改后缓存缺少精细失效机制 | 依赖图与接口指纹 | 支持增量编译 |
| 模型上下文包含大量无关声明 | 符号依赖分析和接口筛选 | 减少上下文占用 |
| 动态程序可以影响宿主进程 | 独立进程、资源限制、受控能力接口 | 限制不可信代码的执行权限 |

这些是后续工程方向。尤其是涉及 Query 的优化，需要先明确副作用、声明可见性和失败语义，才能判断缓存或并行执行是否保持原程序行为。

## 12. 源码阅读与验证

建议先沿 `compile_source → _compile → check → generate` 阅读静态链路，再沿 `query → compile_fragment → load_fragment → conforms` 阅读动态链路。两条路径在同一个检查器中汇合。

| 关注点 | 实现 | 对应测试 |
|---|---|---|
| 语法扩展和代码生成 | [frontend.py](agentlang/frontend.py) | [test_language.py](tests/test_language.py) |
| 作用域、类型推断和调用改写 | [checker.py](agentlang/checker.py) | [test_checker.py](tests/test_checker.py) |
| 类型兼容性与运行时反射 | [typesys.py](agentlang/typesys.py) | [test_typesys.py](tests/test_typesys.py) |
| 模块依赖、加载和导出 | [modules.py](agentlang/modules.py)、[session.py](agentlang/session.py) | [test_integration.py](tests/test_integration.py) |
| 动态编译和失败处理 | [runtime.py](agentlang/runtime.py)、[errors.py](agentlang/errors.py) | [test_runtime.py](tests/test_runtime.py) |
| 模型接口 | [llm.py](agentlang/llm.py) | [test_provider.py](tests/test_provider.py) |

在项目根目录使用 Python 3.12 运行测试：

```shell
python -m unittest discover -v
```

如果只跟踪一条信息，建议从计算器中的 `a: int` 开始。它先成为表达式的期望类型，再变成生成代码中的 `_al_expected`，随后进入模型上下文和动态入口签名，最终用于检查实际返回值。这条路径串联了 AgentLang 的静态语义、代码生成和运行时设计。
