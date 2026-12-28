# 参与 PyVarTracker 开发

只需记住三件事：准备好环境、先测试再提交、通过自己的分支发起 PR。

## 1. 先准备环境

安装 Git 和 Python（推荐 3.10 或更新版本，提交的代码要兼容 3.7）。首次参与时克隆仓库：

```shell
git clone https://github.com/Seccmu/PyVarTracker.git
cd PyVarTracker
```

在项目根目录创建并激活虚拟环境：

**Windows PowerShell**

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

安装项目和测试依赖：

```shell
python -m pip install -e ".[dev]"
python -m pytest -q
```

环境只需创建一次，之后每次打开新终端激活即可。已有 conda 或 pixi 环境时可以直接使用其中的 Python。PowerShell 阻止激活脚本时，把命令开头的 `python` 换成 `.\.venv\Scripts\python.exe`。

## 2. 先测试再提交

- 修改代码前跑一次全量测试，了解起始状态。
- 修复缺陷时尽量先写出能复现问题的测试，再验证修复。
- 推送前和解决合并冲突后，再跑一次全量测试。
- 看到 `passed` 时核对收集的用例数；`no tests ran` 表示没有运行任何用例，检查当前目录和筛选条件。

常用命令（在项目根目录执行）：

```shell
python -m pytest -q                        # 全部测试
python -m pytest tests/test_snapshot.py -v # 只跑一个测试文件
python -m pytest -k tuple_key -v           # 按名字筛选，此处表示 包含 tuple_key 的用例
```

测试命名和注释规则见 [AGENTS.md](AGENTS.md)。

## 3. 尽量不要直接提交到主分支

主分支是 `master`，不要直接往上面提交。每项改动都开自己的分支，完成后发起 Pull Request（PR），由维护者检查并合入：

```shell
git switch master
git pull --ff-only origin master
git switch -c test/snapshot-depth

# 修改、测试后
git add <文件路径>
git commit -m "test(snapshot): cover the root depth limit"
python -m pytest -q
git push -u origin test/snapshot-depth
```

分支名和提交信息建议带上类型前缀，例如 `feat/sqlite-storage`、`fix/snapshot-cycle`、`docs/setup`，提交信息如 `fix(snapshot): preserve shared children`。

推送被拒绝或主分支无法快进时，先执行 `git status` 和 `git branch -vv` 核对现状并求助维护者，不要用 `git push --force` 或 `git reset --hard`。任务规划见 [PLAN.md](PLAN.md)。
