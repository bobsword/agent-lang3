# AgentLang 语言规范

**草案 0.1 · Python 3.12 后端**

本文定义 AL 程序可观察的行为。库接口见[标准库规范](stdlib-specification.md)，需要确认的两项语义见[设计报告](report.md)。示例描述预期行为，可供实现和测试使用。

## 1. 语言模型

AL 允许程序在执行中请求模型编写一段有返回类型的 AL 程序。这个程序可以调用已有函数、定义新函数和类，也可以继续调用 `self.query`。编译器在每段代码执行前检查它，检查时使用当时可见的 AL 声明。

确定一项行为时，先看 AL 对类型、声明、作用域和 Query 的定义。AL 没有另行规定的普通计算，沿用 [Python 3.12 执行模型](https://docs.python.org/3.12/reference/executionmodel.html)。这一原则适用于 AL 支持的语法，不能据此推断任意 Python 源码都是合法 AL。

| 组件 | 职责 |
| --- | --- |
| AL 编译器 | 解析源码、解析名字、检查类型，生成 Python 源码、AL 声明信息及源位置映射。静态模块与模型输出使用同一套前端规则。 |
| AL 运行时 | 维护程序声明与类型信息，构造模型请求，记录执行历史，调用编译器加载新代码。 |
| Python 3.12 | 执行生成的代码，提供对象、函数调用、异常传播、模块和内存管理。 |

一个 **Session** 是一次 AL 程序运行。多个 Agent 可以在其中共享模块和已登记的声明。每个 Agent 实例拥有自己的执行历史。一次 **Query** 是一次 `self.query` 调用，其中每次向模型请求代码称为一次**尝试**。重试沿用调用标识，递归调用建立新的调用标识。

## 2. 一个完整程序

```al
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

预期打印 `25`。第一次生成的 `square` 在主体运行前登记，第二次生成的代码可以直接调用。静态编译 `start` 时还没有该声明，因此把第二个 Query 换成 `b = square(n + 1)` 会得到名称错误。

## 3. 源文件与语法

一个 UTF-8 编码的 `.al` 文件对应一个模块。用缩进组织块，用 `#` 写行注释。标识符、换行、括号内续行、十进制整数、浮点数、单引号、双引号及三引号字符串沿用 Python 3.12 的词法规则。`agent`、`public`、`private` 和 `type` 在相应声明位置有特殊含义。函数、类或方法体的首个字符串是文档字符串，可以供反射和提示使用。

以下 EBNF 给出核心结构。`name` 表示标识符，`path` 是点分名称，`NL` 是逻辑行结束。`[ ]` 表示可选，`{ }` 表示重复。带引号的符号按字面出现。逗号分隔的参数、实参和类型列表可带尾逗号。

```ebnf
module       = { import | declaration | binding NL } ;
import       = "import" path [ "as" name ] NL
             | "from" path "import" ( "*" | item { "," item } ) NL ;
item         = name [ "as" name ] ;
visibility   = "public" | "private" ;
declaration  = [ visibility ] ( function | class | agent | alias ) ;
binding      = [ visibility ] name [ ":" type ] "=" expr ;
function     = "def" name [ generics ] "(" [ parameters ] ")" [ "->" type ] suite ;
generics     = "[" name { "," name } "]" ;
parameters   = parameter { "," parameter } ;
parameter    = name [ ":" type ] [ "=" expr ] ;
class        = "class" name [ generics ] members ;
agent        = "agent" name [ generics ] members ;
members      = ":" NL INDENT member { member } DEDENT ;
member       = [ visibility ] function | binding NL | name ":" type NL
             | STRING NL | "pass" NL ;
alias        = "type" name [ generics ] "=" type NL ;
type         = atom { "|" atom } ;
atom         = path [ "[" type { "," type } "]" ] | "(" type { "," type } ")" ;
suite        = ":" NL INDENT statement { statement } DEDENT ;
statement    = simple NL | compound | function | class ;
simple       = name ":" type "=" expr | target "=" expr | expr
             | "return" [ expr ] | "raise" [ expr ] | "pass" | "break" | "continue"
             | ("global" | "nonlocal") name { "," name } ;
compound     = "if" expr suite { "elif" expr suite } [ "else" suite ]
             | "while" expr suite | "for" name "in" expr suite
             | "try" suite ( handler { handler } [ "else" suite ] [ "finally" suite ]
                           | "finally" suite ) ;
handler      = "except" path [ "as" name ] suite ;
target       = name | primary "." name | primary "[" expr "]" ;
fragment     = { function | class | agent } { statement } ;
```

- 类型位置的 `None`、`Any` 和预置类型名均可作为 `path`。方法的首个形参 `self` 在调用时绑定到接收者。
- `expr` 支持名字、字面量、`True`、`False`、`None`、元组、列表、字典、括号和后缀操作。`primary` 是原子表达式或对它连续施加属性访问、下标、切片、调用所得的表达式。调用支持位置实参和关键字实参。泛型调用可写成 `f[T](x)`。
- 支持 `**`、一元 `+ -`、`* / // %`、`+ -`、比较、`in`、`not in`、`is`、`is not`、`not`、`and`、`or`。优先级、结合性、链式比较、短路及求值顺序按 [Python 表达式规则](https://docs.python.org/3.12/reference/expressions.html) 执行。
- `fragment` 专用于模型输出。解析时把开头连续的顶层函数、类和 Agent 声明全部归入声明区，首个其他语句开始主体。主体内的嵌套定义按普通局部定义处理。片段末尾没有 `return` 时按返回 `None` 检查。
- `return` 只能出现在函数或片段主体内。`break` 和 `continue` 作用于所在函数内最近的循环。空语句块写 `pass`。裸 `raise` 沿用 Python 的重新抛出语义。

## 4. 模块、绑定与对象

### 4.1 装载与入口

模块顶层包含导入、函数、类、Agent、类型别名和变量定义。编译时收集声明并检查函数体，不执行初始化表达式。加载时依源码顺序求值。提前得知某个名字的类型不会提前执行它的初始化。入口模块加载完成后调用一次无参 `main()`。被导入的模块不自动调用 `main`。

默认导出 `public` 声明。`private` 只限制跨模块导入，模块内部的 Query 与普通函数使用同一套可见性规则。导入顺序、缓存、与 Python 包的互操作见[标准库规范](stdlib-specification.md)。

### 4.2 名字与作用域

函数参数和函数内赋值产生局部绑定。`if`、循环和 `try` 块不引入函数作用域。普通嵌套函数按词法作用域捕获外层绑定。`global` 指向定义模块的全局变量，`nonlocal` 要求存在外层函数绑定。局部名字在赋值前读取时，若编译器能静态判定则报告未初始化，否则按 Python 的运行时异常处理。

Query 主体是独立函数，词法外层为 Agent 的定义模块。传入的局部名字只有 `self`、`prompt`、`params`。它还可使用该模块的全局变量、声明、导入、可见的动态声明和预置名字。调用者的栈帧不参与名称查找，`nonlocal` 不能穿透 Query 边界。

| 在生成代码中执行 | 对调用者的影响 |
| --- | --- |
| `return budget`，只有调用者定义了 `budget` | 名称检查失败 |
| `budget = budget - 1`，尚未绑定局部 `budget` | 读取未初始化的局部变量，检查失败 |
| `params = params - 1` | 仅重新绑定形参，调用者可用返回值更新预算 |
| `params["budget"] = 0` | 共享同一字典的调用者看到修改 |
| `self.count = self.count + 1` | 后续使用同一实例的调用可以观察到修改 |

### 4.3 对象共享

赋值、传参、返回均传递对象引用。重新绑定名字只改变该名字指向的对象。修改对象内容对持有同一对象的所有代码可见，包括 Python 库函数。运行时不为 Query 复制参数、冻结字段或自动回写局部变量。模型收到的参数描述不参与执行时的对象绑定。

```al
def change(xs: list[int]) -> None:
    xs.append(2)
    xs = [9]

def main() -> None:
    values = [1]
    change(values)
    print(values)  # [1, 2]
```

类按 `C(...)` 实例化，初始化方法为 `__init__(self, ...)`。实例方法显式写首参数 `self`。类体赋值创建类属性，`self.x = ...` 创建或更新实例属性。可变类属性及函数默认参数的求值时机按 [Python 类与实例规则](https://docs.python.org/3.12/tutorial/classes.html) 和普通函数定义规则处理。需要每个实例独有的列表时，在初始化方法中创建。

## 5. 类型与反射

### 5.1 检查规则

- 核心类型包括 `None`、`bool`、`int`、`float`、`str`、`list[T]`、`dict[K, V]`、`tuple[T1, T2]`、类和 Agent。`number` 表示 `int | float`。`T | U` 接受任一分支的值。`type Result[T] = T | None` 是透明别名。类按声明身份区分。
- 整数与浮点保留 Python 的区别，`/` 对整数也产生浮点数，`//` 向下取整。`bool` 沿用 Python 与 `int` 的子类型关系。`None` 既表示空值，也表示只含该值的类型。对象相等性与身份分别由 `==` 和 `is` 表达。
- 优先使用显式标注，未标注的局部变量由初值推断。空容器优先采用上下文指定的元素类型。无法推断的未标注位置使用 `Any`，保留 Python 运行时行为。`Any` 不提供静态保证。静态已知的名称错误、参数不匹配、赋值和返回类型冲突必须报告。
- 泛型实参可显式指定或根据实参推断。可变容器按不变类型检查，避免通过别名向已知类型的容器写入不兼容的元素。普通函数无显式返回值时返回 `None`。声明非空返回类型的函数和 Query 若存在可达的隐式空返回，应在编译时诊断。
- 模块编译检查源码中已有的声明。Query 编译使用发起本次尝试时可见的声明。模型输出即使是合法的 Python，也必须先作为 AL 通过解析和类型检查。

### 5.2 类型在运行时的表示

每个 Session 维护一张全局唯一的 AL 类型表。编译器输出逻辑类型描述，运行时关联 Python 类型对象。类型条目至少包含 ID、限定名、种类、类型参数、可见字段及方法签名，文档字符串可选。反射、Schema、Query 提示和结果检查使用同一描述。

类型 ID 由类型身份通过纯函数确定。内置类型使用规范名，具名类型使用逻辑模块路径与声明限定名，泛型实例组合原类型 ID 和有序参数 ID，联合类型先展开别名、去重和排序。递归字段引用已命名类型的 ID。相同输入在不同进程中得到相同 ID，不能依赖对象地址、注册先后或 Python 的随机哈希。ID 可以直接用无歧义的规范字符串表示。同一 Session 内同一身份对应不兼容定义时报告冲突。

## 6. Agent 与 Query

### 6.1 成员与结果类型

`agent` 在普通类语义上增加隐式方法 `self.query` 和每个实例独立的历史记录。`model` 提供默认模型配置。`start` 是约定的普通入口，由调用者显式调用。创建实例不会自动请求模型。运行时在首次调用前保证实例历史已初始化。

```al
def query[P, T](self, prompt: str, params: P = None) -> T:
    pass
```

以上为示意签名，省略 `params` 时取 `P = None`。`prompt` 是传给当前任务的文本。`params` 是任意一个 AL 值，可以是字典、对象或元组。编译器从带类型的赋值、已知形参或函数返回位置获取预期类型 `T`。无预期类型时取 `Any`，显式要求 `None` 时才检查空返回。下例把 `list[str]` 作为模型生成代码的返回约束。

```al
def start(self, topic: str) -> list[str]:
    return self.query("列出相关术语", topic)
```

### 6.2 单次调用的执行顺序

1. 按 Python 顺序求值接收者、提示词和参数一次。建立调用记录，关联父调用。重试复用这些对象。
2. 从当前可见声明、类型描述、参数、任务和已有执行历史构建本次模型请求。记录尝试序号和请求，获取模型输出并记录原文。
3. 按 `fragment` 解析。为声明区收集签名，检查新声明和主体。声明区内的函数可以相互引用。以 `T` 检查主体的所有正常返回路径。生成 Python 源码和声明元数据。
4. 准备新声明。全部加载成功后，统一登记名字、AL 类型信息和 Python 对象。登记完成再进入本次调用专有的主体函数。
5. 主体以真实的 `self`、`prompt`、`params` 执行。递归 Query 重复此流程。返回时按 `T` 检查实际结果，尤其是来自 `Any` 或 Python 的值。保持对象身份，不通过 JSON 重建结果。
6. 记录结果摘要并返回。任一阶段失败时先保存对应尝试的错误，再决定重试或传播异常。

### 6.3 动态声明的生命周期（暂定）

**提交点在声明全部加载成功之后、主体开始之前。** 这是当前实现和验收的依据，详见[报告第一项](report.md)。

| 情况 | 后续 Query 可见性 |
| --- | --- |
| 解析、类型检查、生成或声明加载失败 | 本批新增名字、签名、类型和对象均不可见 |
| 登记完成，主体尚未结束 | 同一 Session 中有权限访问该模块的嵌套 Query 已能使用新声明 |
| 主体异常或结果检查失败 | 已登记声明继续存在，错误另行记录 |
| 开始新的 Session | 不继承上次运行的动态声明 |

动态声明归入 Agent 定义模块，按模块名和声明名定位。相同模块中的其他 Agent 也能使用它们，跨模块仍按正常导入规则。已编译的静态代码不能假设未来的声明必然存在。第一版同一作用域的动态声明禁止重名，重试时向模型提供已有签名，建议直接复用。普通变量的再次赋值和局部遮蔽遵循 Python 规则。

被登记的函数或类的外层是模块，不能隐式捕获生成它的 `params`、`prompt` 或 Agent 实例。需要这些值时显式传参。主体的临时变量、返回入口和本地定义不加入模块。已登记函数对模块全局变量的读取应看到后续更新。若实现使用临时命名空间加载，须避免让函数永久引用过期的全局字典。

登记的原子性仅覆盖声明信息与绑定。类体、默认实参等求值期间发生的外部写入或共享对象变更遵循 Python 行为。加载失败时移除本批声明，无法由此撤销已经发生的副作用。

### 6.4 执行历史与模型上下文（暂定）

同一 Agent 的所有调用共享一份 **Execution History**。每次尝试从它构造当次的 **LLM Context**。前者保留实际发生的请求、输出、结果与错误，后者是发给模型的消息序列。修改、摘要或裁剪消息不改写历史。不同 Agent 实例默认不共享历史。

第一版在请求容纳得下时使用完整历史，包括兄弟调用的尝试。新请求只加入一次。超出可用窗口时按[标准库规范](stdlib-specification.md)报告，保留原记录。将来可按任务筛选。历史中出现的源码不自动成为可调用的声明，模型也不能通过回忆让某个局部变量在新调用中获得绑定。

### 6.5 异常与重试

普通异常沿 Python 调用栈传播，`try/except/finally` 使用 Python 的匹配与清理规则。解析、检查及加载错误带有阶段、AL 文件或片段位置、原因和尝试编号。模型返回错误类型时报告期望类型及实际类型。错误类别见[标准库规范](stdlib-specification.md)。

默认每次调用只尝试一次。宿主可设置编译失败后的有限重试次数。每次重试带入上一次诊断和当前有效签名。声明初始化、主体及返回检查可能已经产生副作用，默认将这些失败交给调用者处理。异常传播不会重置 Agent、撤销文件写入或恢复共享容器。父调用即使捕获异常并继续执行，历史仍保留子调用的失败记录。

## 7. 编译器与运行时的交界

下表约定跨阶段传递的信息，不要求编译器用特定实现语言或特定函数名。

| 操作 | 输入 | 输出 |
| --- | --- | --- |
| 编译模块 | AL 源码、逻辑模块名、依赖接口 | Python 源码、导出描述、类型信息、位置映射 |
| 编译片段 | 模型输出、所属模块当前声明、`self` 与参数类型、预期结果类型 | Python 声明和主体入口、待登记信息、位置映射，或 AL 诊断 |
| 装载片段 | 片段产物、Session 的模块绑定 | 已登记声明、本次入口，或加载错误 |
| 调用入口 | Agent、提示词、原始参数对象 | AL 值或异常 |

普通函数、对象、调用栈和异常不要求再由 AL 模拟。运行时执行编译器生成的 Python，模型输出走 AL 前端。生成代码与宿主共享进程时，类型检查不能提供进程隔离。

## 8. 最小验收场景

A 在局部变量中保存 `budget = 100`，依次调用同一 Agent 上的 B、C。B 的模型输出如下。

```al
def square(x: int) -> int:
    return x * x

raise ValueError("B failed")
```

A 捕获 `ValueError` 后调用 C，传入 `4`。C 生成 `return square(params)`，结果应为 `16`。A 的预算仍为 `100`。历史中 B 的错误先于 C 的请求。另做四次独立测试。

1. 将 B 的主体改为读取未传入的 `budget`。整段检查失败，`square` 不可见。
2. 将 B 改成对共享字典写入后抛错。A 能观察到该写入。
3. 在 B 的声明区加入第二个加载失败的类。两个声明都不得残留在符号表、类型表或 Python 名字空间。
4. 新开 Session，直接让 C 调用 `square`。预期名称检查失败。
