from std.llm import mock
from std.history import attempts

agent Delegator:
    model = mock([
        "def double(x: int) -> int:\n    return x * 2\nreturn self.query('子任务', params)",
        "return double(params)"
    ])

    def start(self, x: int) -> int:
        return self.query("定义函数并委托计算", x)

def main() -> None:
    worker = Delegator()
    print(worker.start(21))
    for item in attempts(worker):
        print(item.query_id, item.parent_id, item.status)
