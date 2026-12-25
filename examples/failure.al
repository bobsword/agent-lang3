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
