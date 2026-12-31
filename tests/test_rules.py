"""每个插件都要过的，一般不用改。"""

import json
import re
import tomllib
from importlib.metadata import entry_points
from pathlib import Path

from eavekit import Kit, check

from eavekit_search import SearchPlugin

ROOT = Path(__file__).parent.parent


def test_easy_to_maintain(lab):
    assert check.problems(Kit(lab.site, [SearchPlugin()])) == []


def test_same_version_everywhere():
    here = SearchPlugin.version
    assert tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"] == f"{here}+eave"
    assert json.loads((ROOT / "web/package.json").read_text("utf-8"))["version"] == here
    assert f"protocol: '{SearchPlugin.protocol}'" in (ROOT / "web/index.js").read_text("utf-8")


def test_changelog():
    """最新一段就是当前版本，每个版本都有更新内容、升级和回退三项。发布说明直接取这里的文字。"""
    parts = re.split(r"^## +", (ROOT / "CHANGELOG.md").read_text("utf-8"), flags=re.M)[1:]
    assert re.match(rf"{re.escape(SearchPlugin.version)} - (\d{{4}}-\d{{2}}-\d{{2}}|未发布)\n", parts[0])
    for part in parts:
        assert re.findall(r"^\*\*(.+)\*\*$", part, re.M) == ["更新内容", "升级", "回退"], part.splitlines()[0]


def test_can_be_made_without_arguments():
    """以后要能在后台安装，创建时不能要参数。站点非传不可的，删掉这条，并在说明里写清楚。"""
    assert SearchPlugin().name == "search"


def test_can_be_found():
    """后台安装靠安装包里的入口点找到插件类。"""
    here = [e for e in entry_points(group="eavekit.plugins") if e.name == SearchPlugin.name]
    assert [e.load() for e in here] == [SearchPlugin]


def test_upgrade_twice_and_stop_twice(lab):
    lab.kit.prepare()
    lab.kit.check()
    lab.kit.stop()
    lab.kit.start()
    assert Kit(lab.site, [SearchPlugin()]).pending() == []
