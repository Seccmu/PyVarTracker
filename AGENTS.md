# PyVarTracker 贡献指南

本文件适用于整个仓库，包括 `src/` 与 `tests/`。开始工作前查看 [PLAN.md](PLAN.md) 的当前进度，涉及行为约定时查阅 [DESIGN.md](DESIGN.md)。

## Python 注释与 docstring

1. 所有代码注释和 docstring 使用英文。保留有业务含义的原文和用于验证 Unicode 行为的测试数据。
2. 模块、类、函数和方法都写 docstring，包括包的私有成员、嵌套定义和测试。魔术方法按下文的例外规则处理。
   使用 Google 风格，起止三重双引号各自独占一行，简短说明也遵守此格式。首段概括用途，按需添加下列节，节间空一行，节内缩进四个空格。
   - `Args:` 说明参数含义、单位及有效范围，省略隐式的 `self` 和 `cls`。
   - `Returns:` 或 `Yields:` 说明结果与特殊返回值。无返回值的过程可省略。
   - `Raises:` 列出调用方会收到的异常及触发条件。
   - `Attributes:` 说明类属性的含义与约束。
3. 仅在需要解释设计原因时添加行内或块注释。说明选择背后的约束、取舍或可能引入的错误，省略读代码即可看出的操作步骤。
4. 记录容易忽略的边界、单位、所有权、并发条件和副作用。调用方需要了解的约束写在 docstring 中，局部实现的约束写在相关代码附近。
5. 对易误用的接口，用 `Warning:` 明确触发条件、后果和正确用法。对易误改的实现，在关键位置说明必须保持的条件。
6. 逻辑源自规范、RFC、issue 或设计记录时，在相关代码附近标注可定位的出处，例如 `RFC 8259, section 6`、issue 链接或 `DESIGN.md, section 6.3`。
7. 临时方案用 `TODO`，已知缺陷用 `FIXME`。写明受影响的场景及后续处理或移除条件，有对应 issue 或计划阶段时一并标注。

### 魔术方法的 docstring

- 行为完全符合 Python 的通用预期时，省略 docstring。例如仅按参数初始化实例属性的 `__init__`。
- 行为偏离标准语义，或存在使用者无法从方法名推断的重要副作用或约束时，写明触发条件和影响。按具体实现判断，同名方法可以有不同处理。
- 例如 `SnapshotLimits.__post_init__` 需要说明只有 `max_depth` 允许为零。测试替身的 `__iter__` 若刻意抛出异常，也应说明原因。

### 格式示例

```python
def capture(self, value: Any) -> Optional[Snapshot]:
    """
    Detach a value on the calling thread.

    Args:
        value: Current value of one top-level variable.

    Returns:
        A snapshot on success, or None if capture fails in default mode.

    Raises:
        Exception: The original capture error in strict mode.

    Warning:
        Concurrent writes can produce an inconsistent snapshot. Use the same lock for capture
        and mutation when consistency is required (DESIGN.md, section 3.2).
    """
```

## pytest 测试函数命名

- 测试函数名使用全小写的英文 `snake_case`，以 `test_` 开头。
- 推荐模式为 `test_<主体或行为>_<期望结果>_<条件>`。尽量让读者从名字看出测什么、期望什么、在什么条件下发生。
- 去掉 `test_` 并将下划线换成空格后，名字应读作一句简短的英文陈述。优先写出可观察的结果，可用 `when`、`after` 或 `for` 引出条件。

现有用例示例

- `test_capture_preserves_the_value_when_a_tuple_key_is_truncated`
- `test_capture_resets_budgets_after_nested_truncation`

## 测试工作约定

1. 编写测试前先按 [DESIGN.md](DESIGN.md) 提取本阶段的行为要求和验收场景，再读实现。同步维护[需求与测试对应表](TEST_MATRIX.md)，标明条款、可观察的结果、具体用例和待验证项。
2. 从设计、接口契约或可独立推导的样例确定预期结果。避免复制被测算法计算期望值。发现设计与实现冲突时记录差异，待定行为保持待定。
3. 逐项检查正常输入、非法输入、异常路径、状态变化与资源限制。对数值边界检查临界值前、临界值和临界值后，断言返回值、异常和相关副作用。
4. 单独验证并发、状态隔离、数据一致性和失败后的恢复。优先用同步原语或可控的错误注入复现时序，避免依赖休眠或偶然的线程调度。
5. 写完后对照设计复查遗漏，设想哪些错误实现仍能通过测试，例如边界比较符改变、字段丢失或诊断重复计数。为这些错误补充能识别它们的断言。
6. 全量验收目标为测试全部通过，整个 `src/vartrc` 包的语句和分支覆盖率均为 100%。禁止为达标删除有效断言、放宽预期、跳过失败用例或缩小统计范围。
7. 在 [PLAN.md](PLAN.md) 区分已编写、已执行、实测覆盖率和待验证场景。记录运行环境、命令、结果及遗漏，需求覆盖情况以对应表逐项核对。

## 工程约定

- 兼容 Python 3.7，核心仅依赖标准库。Python 行宽为 120，沿用项目的命名、缩进和空行风格。
- 从同一本地模块导入超过三项时使用 `from ... import *`。
- 编码助手按项目约定，在用户明确要求后再在本地运行调试、测试或构建。
- 推进开发阶段时更新 [PLAN.md](PLAN.md)，区分已编写的实现与实际完成的验证。
