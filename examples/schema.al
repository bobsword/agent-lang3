from std.reflect import json_schema

def main() -> None:
    print(json_schema[list[int]]())
