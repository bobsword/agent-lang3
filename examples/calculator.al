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
