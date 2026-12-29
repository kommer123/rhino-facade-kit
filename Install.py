# -*- coding: utf-8 -*-
"""Optional Rhino 7 IronPython 2.7 alias setup. Run with _RunPythonScript.

No file copying, plug-in installation, network access or document edits.
Run this same file again to remove only its own exact command alias.
"""
import Rhino
import rhinoscriptsyntax as rs
from System.IO import File, Path

TITLE = u"Rhino 7 | FacadeKit"
ALIAS = u"FacadeKit"
SCRIPT = u"Rhino7_Station_Facade.py"


def tell(message):
    rs.MessageBox(message, 0, TITLE)


def confirm(message):
    # Yes/No, question, default No.
    return rs.MessageBox(message, 4 + 32 + 256, TITLE) == 6


def setup(location):
    if not location or not File.Exists(location):
        tell(u"无法定位安装脚本。请解压整个工具包，在 Rhino 中用 _RunPythonScript 选择 Install.py。")
        return
    folder = Path.GetDirectoryName(Path.GetFullPath(location))
    target = Path.Combine(folder, SCRIPT)
    if u'"' in target or any(ord(c) < 32 for c in target):
        tell(u"路径包含引号或控制字符，无法安全创建命令宏。请换一个目录后重试。")
        return
    macro = u'! _-RunPythonScript "' + target + u'"'
    aliases = Rhino.ApplicationSettings.CommandAliasList
    existing = [name for name in aliases.GetNames() if name.lower() == ALIAS.lower()]
    if existing:
        name = existing[0]
        if len(existing) != 1 or aliases.GetMacro(name) != macro:
            tell(u"FacadeKit 已被其他别名或其他目录的版本占用，未作更改。"
                 u"如需更换目录，请先从原目录再次运行 Install.py 卸载，"
                 u"或到 Rhino 的“选项 → 别名”中核对。")
            return
        if not confirm(u"本目录的 FacadeKit 已安装。\n\n是否移除命令别名？脚本和模型文件都会保留。"):
            return
        # Recheck ownership after the dialog before touching any settings.
        if (aliases.GetMacro(name) == macro and aliases.Delete(name)
                and not aliases.IsAlias(name)):
            tell(u"已移除 FacadeKit 命令别名。")
        else:
            tell(u"未能确认移除结果，请到 Rhino 的“选项 → 别名”中核对。")
        return

    if not File.Exists(target):
        tell(u"找不到同目录的主脚本。请完整解压工具包后重试。\n\n" + target)
        return
    if Rhino.Commands.Command.IsCommand(ALIAS):
        tell(u"Rhino 已有同名命令 FacadeKit，未作更改。仍可用 _RunPythonScript 直接运行主脚本。")
        return
    if not confirm(u"是否为当前 Rhino 用户添加命令别名 FacadeKit？\n\n" + target +
                   u"\n\n文件会保留在原目录。移动工具包前，请再次运行本脚本移除别名。"):
        return
    if (not aliases.IsAlias(ALIAS) and aliases.Add(ALIAS, macro)
            and aliases.GetMacro(ALIAS) == macro):
        tell(u"已添加别名。请在 Rhino 命令行输入 FacadeKit 并按回车。\n再次运行 Install.py 可移除别名。")
    else:
        tell(u"未能确认别名设置，请到 Rhino 的“选项 → 别名”中核对。也可用 _RunPythonScript 直接运行主脚本。")


def main():
    try:
        location = globals().get("__file__")
        # Some Rhino/editor builds do not expose a script path. Never guess
        # from the current drawing or working directory in that case.
        if not location or not File.Exists(location):
            location = rs.OpenFileName(u"请在解压后的工具包目录中选择 Install.py",
                                       u"安装脚本 (Install.py)|Install.py||")
            if not location:
                return
            if Path.GetFileName(location).lower() != u"install.py":
                tell(u"没有选中 Install.py，未作更改。")
                return
        setup(location)
    except Exception as error:
        tell(u"未能完成别名设置。可用 _RunPythonScript 直接运行主脚本。\n\n%s" % error)


if __name__ == "__main__":
    main()
