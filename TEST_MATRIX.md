# PyVarTracker 需求与测试对应表

条款来自 [DESIGN.md](DESIGN.md)。下表列出阶段 1 的可观察行为和 pytest 函数名，同一函数的参数组合共用一行。
具体预算单位、诊断键和 JSON 版本遵循[当前内部接口](PLAN.md#已实现的内部接口)。运行环境和实测结果见[验证记录](PLAN.md#验证记录)。

在已安装 `.[dev]` 的项目环境中，从仓库根目录运行全量验收。核对所有收集到的用例均通过，并检查语句和分支缺口。

```shell
python -m pytest -q --cov=src/vartrc --cov-branch --cov-report=term-missing --cov-fail-under=100
```

## 配置和预算 · [test_limits.py](tests/test_limits.py)

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §2.6、§6.2 | 五种限制逐项拒绝负数、浮点数和布尔值，错误指出字段 | `test_limits_reject_invalid_numbers` |
| §6.2 | 除深度外各限制拒绝 0、接受 1 | `test_positive_limits_reject_zero_and_accept_one` |
| §2.6 | 创建采集器时立即拒绝非法配置对象和非布尔严格开关 | `test_snapshotter_rejects_invalid_options_before_capture` |
| §6.2 | 深度为 0 时仅截断非空容器，标量和空容器完整保留 | `test_zero_depth_truncates_only_nonempty_containers` |
| §6.2 | 容器独立计数，字典按键值对计项，越界才截断 | `test_item_limit_counts_dictionary_pairs_per_container` |
| §6.2 | 节点预算为 1 时保留根节点，区分空容器和截断 | `test_one_node_keeps_only_the_root` |
| §6.2 | 单项字典有 2、3、4 个节点预算时均只输出完整键值对 | `test_node_limit_requires_room_for_both_key_and_value` |
| §6.1、§6.2 | 字符串按码点、字节串按字节截断，保留原长和原因 | `test_string_limit_counts_code_points_or_raw_bytes` |
| §2.6、§6.2 | 兄弟节点共用字节预算，整数超限后下一次采集预算恢复 | `test_capture_shares_the_byte_budget_across_siblings_and_resets_after_failure` |

## 快照、并发和诊断 · [test_snapshot.py](tests/test_snapshot.py)

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §2.1、§6.1 | 原对象清空后共享子节点仍完整，仅回到祖先的引用标记为循环 | `test_capture_preserves_shared_children_when_they_reference_an_ancestor` |
| §2.1、§6.1 | 非空集合和冻结集合保留类型、成员，源集合修改不影响快照 | `test_capture_detaches_nonempty_sets_without_assuming_iteration_order` |
| §6.1 | 未知子类只显示类型名，跳过实例及元类的自定义钩子 | `test_capture_skips_user_hooks_for_unsupported_list_subclasses` |
| §6.2 | 复合键耗尽预算时仍为对应值保留节点 | `test_capture_preserves_the_value_when_a_tuple_key_is_truncated` |
| §6.2 | 嵌套限制分别计数，下一次采集恢复预算 | `test_capture_resets_budgets_after_nested_truncation` |
| §6.1、§6.3 | 编码区分同形异类键，保留大整数、特殊浮点和字节串 | `test_encoding_preserves_key_types_when_keys_look_alike_as_strings` |
| §6.2、§6.3 | Unicode 转义后仍超限时，分别记录采集截断和编码失败 | `test_encoding_rejects_the_snapshot_when_unicode_escapes_exceed_the_byte_limit` |
| §2.6、§6.2 | 超大整数采集失败与业务值 None 可区分，严格模式抛出原异常 | `test_capture_rejects_oversized_integers_but_accepts_none` |
| §2.6、§3.2 | 遍历中改变列表长度，两种模式均记录失败且能继续采集 | `test_capture_handles_a_list_size_change_during_traversal` |
| §3.2、§6.2 | 四线程重叠访问共享子列表时隔离路径和预算，累计每次截断 | `test_concurrent_captures_isolate_budgets_and_accumulate_diagnostics` |
| §2.6、§6.3 | 读取诊断得到独立副本，计数按实例累计 | `test_diagnostics_return_independent_copies_of_cumulative_counts` |

## 编码和典型负载 · [test_codec.py](tests/test_codec.py)

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §6.1、§6.2 | 成功编码后父子节点各保留原长和截断原因，布尔值保持 JSON 布尔类型 | `test_encoding_preserves_nested_truncation_and_original_sizes` |
| §6.2 | 文档上限恰好等于实际字节数或多 1 字节时成功，少 1 字节时拒绝 | `test_encoding_accepts_the_exact_document_size_and_rejects_one_byte_less` |
| §2.6、§6.3 | 严格模式下编码超限记录诊断，后续正常文档仍可编码 | `test_strict_mode_records_oversized_documents_and_recovers` |
| §2.6、§6.3 | 非法根节点触发类型错误，写入侧两种模式均只计编码失败 | `test_encoding_reports_invalid_roots_without_charging_the_byte_limit` |
| §1、§6.2 | 默认限制下逐项核对 1000 个字典条目的编码结果 | `test_default_limits_preserve_a_thousand_dictionary_entries` |

## Hypothesis 性质测试 · [test_snapshot_properties.py](tests/test_snapshot_properties.py)

全量 pytest 自动收集以下用例。单独运行 `python -m pytest -q tests/test_snapshot_properties.py --hypothesis-show-statistics` 可查看每项性质的有效样例数、生成重试和失败情况。

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §2.1、§6.1 | 共享子列表和外层字典清空后，已采集快照的编码仍与修改前一致 | `test_snapshot_keeps_its_encoding_after_shared_inputs_change` |
| §6.2 | 在嵌套结构中同时限制节点数、深度和每个容器的项数，逐节点核对截断标记与累计诊断 | `test_nested_captures_obey_all_container_limits_and_report_each_truncation` |
| §6.1、§6.2 | 不同长度的元组键即使被截断，也保留其匹配的值和完整键值对 | `test_compound_keys_keep_their_matching_values_under_node_pressure` |
| §6.1、§6.2 | 任意文本和字节串保留允许的最长前缀、原长和截断状态 | `test_text_and_bytes_keep_the_longest_allowed_prefix` |
| §6.2、§6.3 | 同一快照在随机字节上限及实际文档长度临界值附近，要么完整编码，要么记录超限失败 | `test_encoding_succeeds_exactly_when_the_complete_document_fits` |
| §6.2、§6.3 | 节点预算耗尽后重复采集有序输入，编码与新采集器一致 | `test_repeated_captures_match_a_fresh_reader_after_truncation` |
| §2.6、§6.2 | 字节耗尽后再采集整数触发失败，下一次采集可使用全部字节预算 | `test_capture_restores_the_full_byte_budget_after_failure` |

## 后续验收项

以下行为待相应阶段实现和验证。新增用例时将对应条款移入上方测试表，保留仍待验收的行为。

| 设计条款 | 待验证行为 | 计划阶段 |
| --- | --- | --- |
| §3.1、§5 | 默认工作区隔离、显式共享目录、本机 SQLite WAL 并发读写与只读查询 | 2 |
| §3.3、§5 | 新实例接管后从空状态开始，旧实例写入失效，心跳独立于值更新 | 2、3 |
| §2.2–2.5 | 顶层调用与绑定对象等价，名称校验、批量可见、未提及项保留、同名完整替换与显式移除 | 2、3 |
| §2.1、§2.6、§3.2–3.3 | 显式调用、全局禁用、同步与后台错误隔离、多线程写入顺序、子进程独立初始化 | 3 |
| §6.2–6.3 | 调用线程完成采集，后台编码写入，队列和存储有界，故障恢复后最终值可见 | 2、3 |
| §4、§5、§7 | CLI 和 HTML 晚启动、刷新、暂停、失联显示，查看器退出后采集继续 | 4、5 |
| §2.1、§6.1 | NumPy 和 pandas 的形状、类型、索引、截断及对象元素隔离 | 可选类型适配 |
| §1、§6.3、§9 | Windows/Linux、Python 3.7 和较新版本安装兼容性，双进程按 100 ms 及更长间隔持续上报和开销测量 | 6 |
