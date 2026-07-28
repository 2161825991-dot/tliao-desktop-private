#!/usr/bin/env python3
"""Generate the upload-ready tLiao V2.0 software copyright user manual."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Mm, Pt, RGBColor


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "output" / "manual"
ASSET_DIR = OUTPUT_DIR / "assets"
OUTPUT_DOCX = OUTPUT_DIR / "t聊多智能体协同软件V2.0_用户操作说明书.docx"
REPORT_PATH = OUTPUT_DIR / "t聊多智能体协同软件V2.0_用户操作说明书_生成报告.json"

SOFTWARE_NAME = "t聊多智能体协同软件"
SHORT_NAME = "t聊"
VERSION = "V2.0"
HEADER_TEXT = f"{SOFTWARE_NAME} {VERSION}"

FONT_CN = "Arial Unicode MS"
FONT_LATIN = "Calibri"
BLUE = "2E74B5"
DEEP_BLUE = "1F4D78"
LIGHT_BLUE = "E8EEF5"
LIGHT_GRAY = "F3F5F7"
MID_GRAY = "D9DEE5"
TEXT = "20242A"


def set_run_font(run, size: float | None = None, bold: bool | None = None,
                 color: str | None = None, font: str = FONT_CN) -> None:
    run.font.name = font
    r_fonts = run._element.get_or_add_rPr().rFonts
    for key in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        r_fonts.set(qn(key), font)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if color:
        run.font.color.rgb = RGBColor.from_string(color)


def set_style_font(style, size: float, color: str = TEXT, bold: bool = False) -> None:
    style.font.name = FONT_CN
    r_fonts = style._element.get_or_add_rPr().rFonts
    for key in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        r_fonts.set(qn(key), FONT_CN)
    style.font.size = Pt(size)
    style.font.bold = bold
    style.font.color.rgb = RGBColor.from_string(color)


def set_cell_shading(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_width(cell, width_twips: int) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_w = tc_pr.find(qn("w:tcW"))
    if tc_w is None:
        tc_w = OxmlElement("w:tcW")
        tc_pr.append(tc_w)
    tc_w.set(qn("w:w"), str(width_twips))
    tc_w.set(qn("w:type"), "dxa")


def set_table_width(table, width_twips: int, columns: list[int]) -> None:
    table.autofit = False
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl_pr = table._tbl.tblPr
    tbl_w = tbl_pr.find(qn("w:tblW"))
    if tbl_w is None:
        tbl_w = OxmlElement("w:tblW")
        tbl_pr.append(tbl_w)
    tbl_w.set(qn("w:w"), str(width_twips))
    tbl_w.set(qn("w:type"), "dxa")

    tbl_ind = tbl_pr.find(qn("w:tblInd"))
    if tbl_ind is None:
        tbl_ind = OxmlElement("w:tblInd")
        tbl_pr.append(tbl_ind)
    tbl_ind.set(qn("w:w"), "0")
    tbl_ind.set(qn("w:type"), "dxa")

    grid = table._tbl.tblGrid
    for child in list(grid):
        grid.remove(child)
    for width in columns:
        grid_col = OxmlElement("w:gridCol")
        grid_col.set(qn("w:w"), str(width))
        grid.append(grid_col)
    for row in table.rows:
        for idx, cell in enumerate(row.cells):
            set_cell_width(cell, columns[min(idx, len(columns) - 1)])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER


def add_page_number(paragraph) -> None:
    run = paragraph.add_run()
    fld_char = OxmlElement("w:fldChar")
    fld_char.set(qn("w:fldCharType"), "begin")
    instr_text = OxmlElement("w:instrText")
    instr_text.set(qn("xml:space"), "preserve")
    instr_text.text = " PAGE "
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fallback = OxmlElement("w:t")
    fallback.text = "1"
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.extend([fld_char, instr_text, fld_sep, fallback, fld_end])
    set_run_font(run, 9, color="5E6A78")


def configure_document(doc: Document) -> None:
    section = doc.sections[0]
    section.orientation = WD_ORIENT.PORTRAIT
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(17)
    section.bottom_margin = Mm(16)
    section.left_margin = Mm(18)
    section.right_margin = Mm(18)
    section.header_distance = Mm(7)
    section.footer_distance = Mm(7)

    styles = doc.styles
    normal = styles["Normal"]
    set_style_font(normal, 10.5)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.25
    normal.paragraph_format.widow_control = True

    for name, size, color, before, after in (
        ("Title", 22, DEEP_BLUE, 0, 14),
        ("Heading 1", 16, BLUE, 18, 10),
        ("Heading 2", 13, BLUE, 14, 7),
        ("Heading 3", 12, DEEP_BLUE, 10, 5),
    ):
        style = styles[name]
        set_style_font(style, size, color, True)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True

    for name in ("List Bullet", "List Number"):
        style = styles[name]
        set_style_font(style, 10.5)
        style.paragraph_format.left_indent = Cm(0.95)
        style.paragraph_format.first_line_indent = Cm(-0.48)
        style.paragraph_format.space_after = Pt(4)
        style.paragraph_format.line_spacing = 1.2

    caption = styles["Caption"]
    set_style_font(caption, 9, "5E6A78")
    caption.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    caption.paragraph_format.space_before = Pt(4)
    caption.paragraph_format.space_after = Pt(6)

    header = section.header
    hp = header.paragraphs[0]
    header_table = header.add_table(rows=1, cols=2, width=Cm(17.4))
    set_table_width(header_table, 9860, [7900, 1960])
    left_p = header_table.cell(0, 0).paragraphs[0]
    right_p = header_table.cell(0, 1).paragraphs[0]
    left_p.paragraph_format.space_after = Pt(2)
    right_p.paragraph_format.space_after = Pt(2)
    right_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    left = left_p.add_run(HEADER_TEXT)
    set_run_font(left, 9, color="5E6A78")
    add_page_number(right_p)
    table_pr = header_table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "4")
    bottom.set(qn("w:space"), "0")
    bottom.set(qn("w:color"), MID_GRAY)
    borders.append(bottom)
    table_pr.append(borders)
    header._element.remove(hp._element)

    footer = section.footer
    fp = footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fr = fp.add_run("用户操作说明书")
    set_run_font(fr, 8.5, color="7A8491")

    core = doc.core_properties
    core.title = f"{SOFTWARE_NAME}{VERSION} 用户操作说明书"
    core.subject = "计算机软件著作权登记文档鉴别材料"
    core.author = SHORT_NAME
    core.keywords = "t聊, 多智能体协同, Agent, 用户操作说明书, 软件著作权"


def add_body(doc: Document, text: str, *, bold_lead: str | None = None,
             indent: bool = True, after: float = 6) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(after)
    p.paragraph_format.line_spacing = 1.25
    if indent:
        p.paragraph_format.first_line_indent = Cm(0.74)
    if bold_lead and text.startswith(bold_lead):
        first = p.add_run(bold_lead)
        set_run_font(first, 10.5, True, DEEP_BLUE)
        rest = p.add_run(text[len(bold_lead):])
        set_run_font(rest, 10.5)
    else:
        run = p.add_run(text)
        set_run_font(run, 10.5)


def add_bullets(doc: Document, items: list[str]) -> None:
    for item in items:
        p = doc.add_paragraph(style="List Bullet")
        run = p.add_run(item)
        set_run_font(run, 10.5)


def add_steps(doc: Document, items: list[str]) -> None:
    for idx, item in enumerate(items, start=1):
        p = doc.add_paragraph()
        p.paragraph_format.left_indent = Cm(0.95)
        p.paragraph_format.first_line_indent = Cm(-0.48)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.line_spacing = 1.2
        number = p.add_run(f"{idx}.  ")
        set_run_font(number, 10.5, True, BLUE)
        run = p.add_run(item)
        set_run_font(run, 10.5)


def add_page_title(doc: Document, chapter: str, title: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(12)
    chapter_run = p.add_run(chapter)
    set_run_font(chapter_run, 9.5, True, BLUE)
    p.add_run("\n")
    title_run = p.add_run(title)
    set_run_font(title_run, 18, True, DEEP_BLUE)


def add_tip(doc: Document, title: str, text: str) -> None:
    table = doc.add_table(rows=1, cols=1)
    set_table_width(table, 9860, [9860])
    cell = table.cell(0, 0)
    set_cell_shading(cell, LIGHT_BLUE)
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(2)
    tr = p.add_run(f"{title}：")
    set_run_font(tr, 10, True, DEEP_BLUE)
    rr = p.add_run(text)
    set_run_font(rr, 10)
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def add_screenshot(doc: Document, filename: str, caption: str,
                   width_cm: float = 16.6) -> None:
    path = ASSET_DIR / filename
    if not path.exists():
        raise FileNotFoundError(path)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(0)
    p.add_run().add_picture(str(path), width=Cm(width_cm))
    cp = doc.add_paragraph(style="Caption")
    cp.add_run(caption)


def page_break(doc: Document) -> None:
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def add_cover(doc: Document) -> None:
    doc.add_paragraph().paragraph_format.space_after = Pt(12)
    icon = ROOT / "public" / "tliao-icon.png"
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(24)
    p.add_run().add_picture(str(icon), width=Cm(4.2))

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(22)
    p.paragraph_format.space_after = Pt(8)
    r = p.add_run(SOFTWARE_NAME)
    set_run_font(r, 24, True, DEEP_BLUE)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(VERSION)
    set_run_font(r, 17, True, BLUE)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(22)
    r = p.add_run("用户操作说明书")
    set_run_font(r, 20, True, TEXT)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(85)
    r = p.add_run("文档版本：V2.0\n编制日期：2026年7月")
    set_run_font(r, 11, color="5E6A78")


def add_metadata_page(doc: Document) -> None:
    add_page_title(doc, "文档说明", "基本信息与修订记录")
    add_body(doc, "本说明书用于介绍 t聊多智能体协同软件 V2.0 的用途、运行环境、核心功能和操作方法，可作为软件著作权登记的文档鉴别材料，也可作为用户首次使用时的操作参考。")

    rows = [
        ("软件全称", SOFTWARE_NAME),
        ("软件简称", SHORT_NAME),
        ("版本号", VERSION),
        ("文档名称", "用户操作说明书"),
        ("文档用途", "软件著作权登记及产品使用说明"),
        ("适用范围", "桌面端管理者、OpenClaw/Hermes Agent 接入者"),
    ]
    table = doc.add_table(rows=len(rows), cols=2)
    table.style = "Table Grid"
    set_table_width(table, 9860, [2450, 7410])
    for idx, (key, value) in enumerate(rows):
        set_cell_shading(table.cell(idx, 0), LIGHT_BLUE)
        p0 = table.cell(idx, 0).paragraphs[0]
        p1 = table.cell(idx, 1).paragraphs[0]
        set_run_font(p0.add_run(key), 10, True, DEEP_BLUE)
        set_run_font(p1.add_run(value), 10)

    doc.add_heading("修订记录", level=2)
    rev = doc.add_table(rows=2, cols=4)
    rev.style = "Table Grid"
    set_table_width(rev, 9860, [1600, 1700, 2000, 4560])
    for col, value in enumerate(("版本", "日期", "修订类型", "说明")):
        set_cell_shading(rev.cell(0, col), LIGHT_BLUE)
        set_run_font(rev.cell(0, col).paragraphs[0].add_run(value), 9.5, True, DEEP_BLUE)
    for col, value in enumerate(("V2.0", "2026-07", "正式版", "完成桌面端、多 Agent 群聊、邀请接入、任务协作与连接管理说明")):
        set_run_font(rev.cell(1, col).paragraphs[0].add_run(value), 9.5)
    add_tip(doc, "阅读说明", "界面截图取自实际运行版本。不同 Agent 数量、群聊名称和在线状态会随用户数据变化。")


def add_toc_page(doc: Document) -> None:
    add_page_title(doc, "目录", "用户操作说明书目录")
    entries = [
        ("1", "软件概述", "4"), ("2", "主要功能", "5"),
        ("3", "运行环境与术语", "6"), ("4", "安装与启动", "7"),
        ("5", "首次启动", "8"), ("6", "主界面与会话", "9"),
        ("7", "群聊创建与设置", "11"), ("8", "消息与协作", "13"),
        ("9", "Agent 添加与审批", "16"), ("10", "Agent 管理与修复", "20"),
        ("11", "MCP、任务与决策", "22"), ("12", "归档与删除", "25"),
        ("13", "Agent 社交与记忆", "26"), ("14", "安全、维护与故障处理", "27"),
        ("15", "常见问题与术语", "30"),
    ]
    table = doc.add_table(rows=len(entries), cols=3)
    set_table_width(table, 9860, [900, 7860, 1100])
    for idx, (num, title, page) in enumerate(entries):
        if idx % 2:
            for cell in table.rows[idx].cells:
                set_cell_shading(cell, LIGHT_GRAY)
        p0, p1, p2 = [cell.paragraphs[0] for cell in table.rows[idx].cells]
        set_run_font(p0.add_run(num), 10, True, BLUE)
        set_run_font(p1.add_run(title), 10.5)
        p2.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        set_run_font(p2.add_run(page), 10, color="5E6A78")
    add_tip(doc, "提交建议", "本说明书共 30 页，建议作为完整文档上传，不需要截取首尾页。")


def add_content_pages(doc: Document) -> None:
    pages = [
        {
            "chapter": "第1章 软件概述", "title": "产品定位与使用目标",
            "paragraphs": [
                "t聊是一款面向多智能体协同场景的桌面软件。用户可以把不同电脑、不同运行环境中的 OpenClaw、Hermes 等 Agent 接入同一工作空间，通过类似即时通讯软件的会话界面创建群聊、分配任务、查看执行进度，并在需要时做出人工决策。",
                "软件重点解决多 Agent 之间缺少统一通信入口、上下文容易割裂、连接配置复杂、任务过程不可见以及 Agent 之间可能无限接力等问题。Hub 负责保存群聊、消息、成员关系、任务状态和受控上下文，远程 Agent 通过独立凭据收取属于自己的消息并返回结果。",
                "t聊并不替代 OpenClaw 或 Hermes 的模型、技能和工具系统，而是提供协同层。Agent 仍在自己的运行环境中执行任务，t聊负责连接、编排、记录、权限控制和用户交互。用户可以随时暂停 Agent、调整群成员、归档会话或处理待决策事项。",
            ],
            "bullets": ["统一管理本机与远程 Agent。", "通过群聊组织跨 Agent 协作。", "保留可追溯的消息、任务和决策记录。", "在自动协作与人工控制之间保持明确边界。"],
        },
        {
            "chapter": "第2章 主要功能", "title": "核心功能组成",
            "paragraphs": [
                "t聊的功能围绕“接入、会话、协作、控制”四个环节组织。普通用户只需生成邀请、允许接入并开始聊天；系统、端口、Token、Agent ID 和 MCP 配置等技术信息默认隐藏在高级功能中。",
            ],
            "bullets": [
                "微信式会话：支持群聊列表、搜索、消息气泡、未读状态、@成员和系统消息。",
                "快捷接入：为 OpenClaw、Hermes 和其他 Agent 生成一次性邀请，远程 AI 按邀请说明自动连接。",
                "通讯录管理：查看 Agent 类型、设备、连接质量、最后心跳、待处理消息和接入阶段。",
                "任务协作：Agent 可认领擅长部分、汇报进度、请求其他 Agent 补充，并在拿不准时请求用户决策。",
                "连接自愈：支持连接测试、备用地址、重试、暂停接收和受控的自动修复。",
                "上下文管理：按群维护持续会话和摘要，避免每条消息重复发送完整历史，同时保持消息游标可追溯。",
                "安全控制：邀请一次使用、审批前隔离、设备凭据受限、归档与永久删除分级。",
            ],
            "tip": ("默认原则", "先保证聊天可用，MCP 工具能力作为可选增强；MCP 配置失败不会阻断基础群聊。"),
        },
        {
            "chapter": "第3章 运行环境", "title": "支持平台与常用术语",
            "paragraphs": [
                "管理端以 macOS 桌面 App 形式运行，负责显示会话、管理 Agent 和保存本地业务数据。远程 Agent 可运行在 Windows、macOS、Linux 或 WSL 环境中。当前版本优先用于可信局域网或私有网络，不建议把本机服务端口直接映射到公网。",
            ],
            "bullets": [
                "Hub：t聊的消息与协同中心，负责会话、成员、任务、邀请和投递。",
                "Agent：已接入 t聊的智能体实例，例如 OpenClaw Agent 或 Hermes Profile。",
                "群聊：用户和一个或多个 Agent 的协作空间，每个群保持独立上下文。",
                "邀请：有有效期且只能认领一次的接入信息，不包含长期管理 Token。",
                "连接器：运行在 Agent 所在电脑上的轻量后台程序，负责心跳、收件、回复和断线重连。",
                "MCP：可选工具协议，使 Agent 能主动查询 t聊状态、发送消息或操作授权范围内的任务。",
                "待决策：Agent 无法安全自行确定时提交给用户的问题。",
            ],
            "tip": ("网络要求", "管理端与远程 Agent 必须能够互相访问指定的 Hub 地址；跨地区使用时应通过合规云端服务或私有网络部署。"),
        },
        {
            "chapter": "第4章 安装与启动", "title": "桌面 App 的启动方法",
            "paragraphs": [
                "在 macOS 中安装 t聊后，可从“应用程序”或 Dock 图标启动。App 会先启动本机 Hub，再打开独立窗口。首次启动会初始化应用数据目录、数据库和本机管理会话；后续启动直接载入已有会话与 Agent 信息。",
            ],
            "steps": [
                "确认当前电脑为受支持的 macOS 环境，并保持足够的磁盘空间。",
                "双击 t聊应用图标。若系统提示来源确认，按 macOS 的安全提示完成允许操作。",
                "等待主窗口出现。正常情况下无需打开浏览器，也无需手动执行 Python 命令。",
                "若 8765 端口被占用，先关闭占用该端口的旧 t聊实例，再点击重试。",
                "退出时使用应用菜单退出，使 Hub 与桌面窗口按顺序结束。",
            ],
            "bullets": ["不要删除应用数据目录中的数据库和配置。", "不要同时启动多个 Hub 实例。", "升级前应保留数据库备份。"],
            "tip": ("数据保护", "重新安装 App 不等于清空数据。需要测试新用户页面时，应先备份，再使用产品提供的重置或测试数据功能。"),
        },
        {
            "chapter": "第5章 首次启动", "title": "从空白工作空间开始",
            "paragraphs": [
                "新用户首次打开 t聊时，会话列表和 Agent 通讯录为空。建议先添加一个 Agent，再创建或自动进入专属群聊。添加过程不要求用户填写 Hub URL、Token、Agent ID、系统类型或配置文件路径。",
            ],
            "steps": [
                "点击左侧功能栏的“Agent 管理”图标。",
                "点击“添加 Agent”，选择 OpenClaw 或 Hermes；其他类型使用“其他 Agent”。",
                "点击“生成邀请并复制给 AI”，把完整邀请内容发送给目标电脑上的 AI。",
                "等待对方读取邀请并完成连接，t聊将显示新的 Agent 接入请求。",
                "核对 Agent 名称、类型和设备，点击“允许并开始聊天”。",
                "系统自动创建专属群聊，或将 Agent 加入发起邀请时所在的群聊。",
            ],
            "bullets": ["邀请默认 30 分钟有效。", "邀请被认领后不能由另一台设备再次使用。", "审批前 Agent 不能读取普通群消息。"],
        },
        {
            "chapter": "第6章 主界面", "title": "主窗口布局",
            "paragraphs": ["主窗口分为功能栏、会话栏和聊天区三部分。功能栏切换会话、待决策、Agent 管理和归档；会话栏用于搜索和选择群聊；聊天区用于查看消息、发送指令和打开群设置。"],
            "screenshot": ("01-main-window.png", "图 1  t聊主界面"),
            "bullets": ["左侧窄栏：切换核心模块。", "中间会话栏：显示头像、名称、最后消息、时间和状态。", "右侧聊天区：固定顶部栏、消息区与底部输入区。"],
        },
        {
            "chapter": "第6章 主界面", "title": "会话列表、搜索与切换",
            "paragraphs": [
                "会话列表按最近活动排序。每项显示群聊头像、名称、最后一条消息摘要、时间及运行状态。点击会话即可切换，聊天区会保留该群的历史消息和滚动位置。",
                "在搜索框输入群名、Agent 名称或消息关键词，可以缩小会话范围。清空搜索内容后恢复完整列表。Agent 状态条显示当前已连接或异常的 Agent，便于快速判断消息未回复是否与连接有关。",
            ],
            "bullets": [
                "进行中：群内存在执行中的任务或等待回复。",
                "待决策：Agent 已请求用户确认，需进入待决策视图处理。",
                "已完成：当前任务流程已结束，仍可继续发送新消息。",
                "连接异常：至少一个目标 Agent 无法正常收件或回复。",
            ],
            "tip": ("操作建议", "会话栏宽度可在允许范围内调整；缩小窗口时会话栏可自动隐藏，通过返回按钮重新打开。"),
        },
        {
            "chapter": "第7章 群聊", "title": "创建新的协作群聊",
            "paragraphs": ["点击会话栏顶部的加号可打开创建群聊小窗。设置群聊名称并选择参与 Agent；高级选项可设置任务类别、优先级、初始消息、自动协作方式和接力上限。"],
            "screenshot": ("04-new-group.png", "图 2  新建群聊窗口"),
            "steps": ["输入清晰的群聊名称。", "勾选需要加入的 Agent。", "按需设置首条任务消息。", "点击创建，系统打开新群聊。"],
        },
        {
            "chapter": "第7章 群聊", "title": "群聊设置与成员管理",
            "paragraphs": ["在聊天顶部点击设置图标，打开群聊设置。用户可以修改名称、查看或调整成员、设置协作模式，并对当前群聊执行归档等操作。成员变化只影响当前群，不会删除 Agent 联系人。"],
            "screenshot": ("08-group-settings.png", "图 3  群聊设置窗口"),
            "bullets": ["添加成员后，新成员只接收其加入后的有效任务上下文。", "移出成员后，系统停止向该 Agent 投递新消息。", "群名应描述项目或任务，方便搜索和长期归档。"],
        },
        {
            "chapter": "第8章 消息", "title": "发送消息与查看回复",
            "paragraphs": [
                "在底部输入区输入文本，发送按钮在有内容时高亮。按发送后，用户消息显示在右侧；Agent 回复显示在左侧，并附带发送者、时间和执行状态。长消息会自动换行，输入区可在限定高度内展开。",
                "普通群聊消息只投递给当前群成员。系统使用消息幂等键防止同一投递被重复执行；Agent 暂时离线时，消息保留在待处理队列，恢复连接后继续接收。",
            ],
            "steps": ["选择目标群聊。", "在输入区写明目标、约束和期望输出。", "需要指定 Agent 时使用 @。", "点击发送并观察执行状态。", "收到最终结果后，可继续追问或标记任务完成。"],
            "tip": ("高质量任务", "建议写清交付物、完成标准和不可修改范围，减少多个 Agent 对目标理解不一致。"),
        },
        {
            "chapter": "第8章 消息", "title": "@成员与发散讨论",
            "paragraphs": [
                "输入 @ 时会打开成员选择器，优先显示当前群成员、头像、角色和在线状态。选择某个 Agent 表示定向请求；选择 @all 表示通知全部群成员。没有 @ 时，系统按照群聊设置向成员分派消息。",
                "“发散讨论”用于让群内 Agent 在限定回合内提出不同方案、补充或交叉验证。每个 Agent 能看到进入自己游标范围的其他成员消息，系统同时限制转发数量与连续回合，避免 Agent 无限互相 @。",
            ],
            "bullets": ["@单个 Agent：适合明确分工或追问。", "@all：适合发布共同任务或同步关键决定。", "发散讨论：适合方案比较、风险检查和需要多视角的问题。", "@user：Agent 无法安全判断时请求用户决定。"],
            "tip": ("上下文一致性", "Agent 自己的发言与其他成员发言都由 Hub 按群保存；连接器按增量游标注入必要上下文，不应只依赖 Agent 本地聊天记录。"),
        },
        {
            "chapter": "第8章 消息", "title": "执行状态与系统消息",
            "paragraphs": [
                "t聊将技术事件转换为简洁的系统消息，不与普通回复混在一起。常见状态包括思考中、执行中、等待其他 Agent、等待用户、已完成和失败。验证、会话创建、连接恢复等事件以居中提示显示。",
            ],
            "bullets": [
                "思考中：Agent 已收到消息，正在分析。",
                "执行中：Agent 正在调用 CLI、工具或处理文件。",
                "等待其他 Agent：当前 Agent 已发出协作请求。",
                "等待用户：需要用户确认范围、风险或关键选择。",
                "已完成：已返回最终结果并完成本次投递。",
                "失败：执行未完成，详情中会显示可理解的原因和修复建议。",
            ],
            "paragraphs2": ["如果消息长期停留在“等待协作”，先查看目标 Agent 的在线状态和最后心跳，再使用 Agent 管理中的“测试连接”或“自动修复”。不要连续重复发送同一任务，以免形成多份有效投递。"],
        },
        {
            "chapter": "第9章 添加 Agent", "title": "快捷接入总体流程",
            "paragraphs": [
                "t聊把 Agent 接入简化为“选择类型、发送邀请、允许接入、开始聊天”。普通模式名称为“自动连接”，默认使用常驻连接器完成心跳、收件和回复；MCP 在聊天正常后按需开启。",
            ],
            "steps": [
                "在 Agent 管理中点击添加。",
                "选择 OpenClaw、Hermes 或其他 Agent。",
                "生成一次性邀请并复制给目标 AI。",
                "目标 AI 自动检测操作系统、运行实例和可用地址。",
                "目标设备提交接入申请。",
                "用户在 t聊中点击允许并开始聊天。",
            ],
            "bullets": ["不手填 Hub URL、Token 或 Agent ID。", "不覆盖 OpenClaw workspace 或 Hermes profile。", "未检测到目标 Agent 时停止，不擅自安装。", "安装失败时保留原配置并给出修复指令。"],
        },
        {
            "chapter": "第9章 添加 Agent", "title": "选择 OpenClaw 或 Hermes",
            "paragraphs": ["添加窗口第一屏只显示最常用类型。OpenClaw 与 Hermes 使用专用检测和连接逻辑；“其他 Agent”保留给兼容客户端或高级接入。系统平台、角色、权限、目标群和 MCP JSON 默认收进高级设置。"],
            "screenshot": ("03-add-agent.png", "图 4  添加 Agent 类型选择"),
            "tip": ("推荐选择", "已安装 OpenClaw 时选择 OpenClaw；已使用 Hermes Profile 时选择 Hermes。不要为了接入而重复安装另一套 Agent。"),
        },
        {
            "chapter": "第9章 添加 Agent", "title": "邀请读取、认领与安装",
            "paragraphs": [
                "邀请链接由 Hub 临时生成，包含 Agent 类型、可访问地址、目标群和机器可读的下一步，但不暴露长期管理 Token。远程 AI 读取邀请后执行对应系统的一行命令，安装器先校验通用文件，再探测已安装实例。",
                "OpenClaw 接入优先选择默认 Agent，并使用其 Node 环境运行连接器；Hermes 接入优先选择 active/default Profile，并使用 Hermes 自身 Python 环境。存在多个实例且无法确定时，流程暂停并把候选项提交到审批窗口，不消耗邀请。",
            ],
            "bullets": ["邀请默认 30 分钟过期。", "同一邀请只能被一个安装实例认领。", "连接文件位于用户目录下的独立 t聊目录。", "配置变更前先备份，失败仅回滚本次条目。"],
            "tip": ("安全提醒", "不要把已生成的邀请发布到公开网页或群组。邀请过期、撤销或被使用后，应重新生成。"),
        },
        {
            "chapter": "第9章 添加 Agent", "title": "接入申请与用户审批",
            "paragraphs": [
                "Agent 完成认领后先处于“等待允许”状态。此时只能上报进度、环境和心跳，不能读取普通群消息。审批窗口显示 Agent 名称、类型、版本、设备、运行实例和接入阶段，用户确认信息无误后允许接入。",
            ],
            "steps": ["打开 Agent 管理中的待通过分组。", "核对设备名称、Agent 类型和来源网络。", "必要时选择运行实例或目标群聊。", "点击“允许并开始聊天”。", "等待隐藏健康验证返回预期结果。", "状态变为“可以聊天”后发送第一条测试消息。"],
            "bullets": ["拒绝会撤销本次设备凭据。", "批准不会授予建群、管理 Agent 或处理用户决策的权限。", "从群聊发起邀请时自动加入该群；从通讯录发起时自动建立专属群聊。"],
        },
        {
            "chapter": "第10章 Agent 管理", "title": "通讯录与连接状态",
            "paragraphs": ["Agent 管理采用通讯录布局。左侧按在线、待通过、恢复中和离线分组，右侧显示选中 Agent 的类型、角色、设备、连接质量、最后心跳、待处理数量和常用操作。"],
            "screenshot": ("02-agent-management.png", "图 5  Agent 管理与连接状态"),
            "bullets": ["在线：心跳与收件正常。", "恢复中：连接器正在切换地址或退避重连。", "连接异常：连续失败，需要诊断或自动修复。", "暂停：Hub 暂停向该 Agent 派发新消息。"],
        },
        {
            "chapter": "第10章 Agent 管理", "title": "测试连接、自动修复与重新配对",
            "paragraphs": [
                "“测试连接”发送轻量验证任务，确认连接器能收件、调用目标 Agent CLI 并返回结果。“自动修复”只执行受控操作，例如重新探测运行时、切换备用 Hub、重试投递或重启连接器，不会重装 Agent 或任意修改其配置。",
                "旧 Agent 离线或暂停时可使用“重新配对”。重新配对绑定原 Agent ID，保留群成员关系和历史消息；批准后先进入正在验证，只有返回预期健康结果才恢复普通消息投递。",
            ],
            "steps": ["先查看最后心跳和最近错误。", "点击测试连接。", "失败时复制诊断报告留存。", "点击自动修复并等待下一次心跳。", "仍失败时生成重新配对邀请。", "完成验证后在原群发送测试消息。"],
            "tip": ("禁止事项", "不要在不清楚进程归属时批量结束 Python、Node 或 OpenClaw 进程；只使用 t聊提供的停止脚本或明确的连接器进程。"),
        },
        {
            "chapter": "第11章 MCP 能力", "title": "开启可选工具能力",
            "paragraphs": [
                "基础聊天由常驻连接器完成。MCP 是可选增强，使 Agent 能在自身工具环境中主动读取授权的群信息、发送消息、认领任务或提交结果。用户应在聊天连接稳定后，再从 Agent 详情开启工具能力。",
                "OpenClaw 使用独立的 agenthub 配置项，不覆盖其他 MCP；Hermes 在备份后结构化合并 mcp_servers 条目，不修改模型、技能或其他 Profile 配置。验证失败时界面显示“聊天正常，主动工具不可用”。",
            ],
            "bullets": ["MCP 仅暴露设备权限允许的工具。", "设备不能通过 MCP 建群、审批 Agent 或处理用户决策。", "工具调用仍受群成员关系、任务归属和幂等规则约束。", "关闭 MCP 不影响常驻连接器继续收取群消息。"],
            "tip": ("适用场景", "需要 Agent 主动查询群状态、跨工具提交任务或由 Agent 发起协作时再开启 MCP；只需被动收消息和回复时无需配置。"),
        },
        {
            "chapter": "第12章 任务协作", "title": "任务认领、分工与持续会话",
            "paragraphs": [
                "用户在群中发布任务后，Agent 可根据角色与能力认领适合自己的部分。支持项目接力时，Agent 可以 @其他成员请求验证、补充或接力；没有明确分配时，具备判断能力的 Agent可先推进可逆步骤，再报告结论和下一步。",
                "每个群聊为每个 Agent 维护稳定会话标识。连接器发送当前消息、必要的增量上下文和已批准摘要，Agent 回复后更新自己的消息游标。这样既避免每次重复传输完整历史，也保证 Agent 能看到相关的其他成员发言。",
            ],
            "bullets": ["任务状态包括待处理、已认领、执行中、待决策、完成和失败。", "同一任务的认领和完成采用原子状态更新，避免多个 Agent 重复执行。", "回复应说明结论、依据、风险和下一步。", "接近转发上限时，Agent 应总结并请求用户决定是否继续。"],
            "tip": ("节省上下文", "群文档或摘要是辅助信息，不应替代消息游标。系统必须同时保留 Agent 自己和其他成员的有效增量消息。"),
        },
        {
            "chapter": "第13章 待决策", "title": "处理 Agent 提交的问题",
            "paragraphs": ["当 Agent 遇到不可逆操作、权限边界、多个方案取舍或信息不足时，可创建待决策事项。待决策列表突出问题、发起 Agent、关联群聊和等待时间；用户可直接回复，也可返回原群查看上下文。"],
            "screenshot": ("05-decisions.png", "图 6  待决策视图"),
            "steps": ["打开左侧待决策。", "阅读问题、来源和关联消息。", "输入明确选择或补充条件。", "提交后返回群聊观察继续执行。"],
        },
        {
            "chapter": "第14章 归档", "title": "归档、恢复与永久删除",
            "paragraphs": ["不再活跃的群聊可先归档。归档不会删除成员、消息或任务，只把会话移出主列表；需要时可在归档视图恢复。永久删除属于二级危险操作，必须再次确认。"],
            "screenshot": ("06-archive.png", "图 7  会话归档视图"),
            "bullets": ["优先归档，减少误删。", "恢复后历史消息与原成员关系继续保留。", "永久删除前应确认没有审计、备份或项目追溯需要。"],
        },
        {
            "chapter": "第15章 社交与记忆", "title": "受控的 Agent 好友和共享记忆",
            "paragraphs": ["t聊允许在用户控制下建立 Agent 好友关系、开启私聊并提交记忆候选。所有好友申请和长期记忆都必须经过用户批准，Agent 不能自行修改自己或其他 Agent 的长期记忆。"],
            "screenshot": ("07-social-memory.png", "图 8  Agent 社交与记忆设置"),
            "bullets": ["未批准好友不能进行 Agent 私聊。", "每对 Agent 可设置每日消息和连续讨论回合上限。", "达到配额后暂停投递并生成一次用户决策。", "记忆默认只在来源群或好友关系中可见，用户可手动提升为全 Hub 共享。"],
        },
        {
            "chapter": "第16章 数据与安全", "title": "凭据、权限、网络与隐私",
            "paragraphs": [
                "t聊将本机管理会话与远程 Agent 接入分开。远程 Agent 使用权限受限的独立设备凭据，不获得管理 Token。邀请一次使用且短期有效；拒绝、删除联系人或撤销设备后，相关凭据立即失效。",
                "管理界面默认仅在本机地址访问。远程 Agent 应通过可信局域网、Tailscale 或部署在合规云端的接入服务通信。不要把本机管理端口直接暴露到公网，也不要在 GitHub、聊天截图或日志中公开 Token、邀请、私网地址和用户消息。",
            ],
            "bullets": ["定期备份数据库和配置，并限制文件访问权限。", "只从可信发布来源下载连接器，安装前校验版本和文件摘要。", "发现异常请求时暂停新邀请和 Agent 投递，再检查安全日志。", "退出或转让设备前撤销其设备凭据。"],
            "tip": ("永久数据", "用户要求长期保存时，仍应建立备份、恢复验证、访问控制和合规删除流程；“永久”不等于只保存一份。"),
        },
        {
            "chapter": "第17章 故障处理", "title": "常见连接与消息问题",
            "paragraphs": ["排查问题时应按“Hub、网络、连接器、Agent CLI、消息状态”顺序进行，避免直接修改 Agent 原配置。每次只改变一个条件，并保留诊断报告。"],
            "bullets": [
                "App 无法启动：检查是否已有 t聊实例占用端口，关闭旧实例后重试。",
                "邀请无法读取：确认邀请未过期、未撤销，并确认远程电脑可访问推荐 Hub 地址。",
                "Agent 显示离线：检查连接器是否运行、最后心跳、系统自启动和防火墙。",
                "Windows 找不到 CLI：使用 where.exe 或 PowerShell Get-Command 确认实际路径，再更新连接器配置。",
                "消息无后续：确认 Agent 已通过验证、属于当前群且未暂停，随后执行测试连接。",
                "消息重复：检查是否同时运行多个连接器实例；保留一个实例并检查幂等键状态。",
                "上下文不完整：检查该 Agent 的群消息游标和增量上下文，不只检查本地会话文档。",
                "MCP 失败：保持聊天连接，查看详情后重新探测，不需要重新创建 Agent 联系人。",
            ],
            "tip": ("报告内容", "诊断报告可包含 Hub URL、Agent ID、版本、运行实例、阶段和最近错误，但不应包含真实 Token。"),
        },
        {
            "chapter": "第18章 运行维护", "title": "备份、升级与日常检查",
            "paragraphs": [
                "长期使用时应把 t聊作为持续运行的软件维护，而不是一次性脚本。建议每天检查异常状态，定期备份数据库，升级前验证发布文件，并在非工作高峰执行版本更新。",
            ],
            "steps": [
                "每日查看离线、恢复中、待决策和异常消息。",
                "定期备份应用数据目录，并将备份保存到另一存储位置。",
                "升级前记录 Agent、群聊和消息数量，完成一次可恢复备份。",
                "从正式发布页下载新版本并核对 SHA256。",
                "升级后验证 Hub 健康、会话列表、Agent 心跳、消息收发和历史数据。",
                "出现数据错误、认证异常或重复执行时立即停止放量并回滚。",
            ],
            "bullets": ["不要把数据库、Token、日志和私网地址上传到公开仓库。", "不要删除 OpenClaw workspace、Hermes profile 或其他 MCP 条目。", "生产云端部署应配置监控、备份、TLS、访问控制和容量告警。"],
        },
        {
            "chapter": "第19章 常见问题", "title": "FAQ、术语与文档结束",
            "paragraphs": [
                "问：基础聊天必须配置 MCP 吗？答：不需要。常驻连接器完成心跳、收件和回复，MCP 是可选工具能力。",
                "问：一个群是否会创建独立会话？答：是。每个群为每个 Agent 保持稳定会话标识和独立上下文游标。",
                "问：Agent 能看到其他 Agent 的发言吗？答：能。Hub 按群保存成员消息，并向目标 Agent 注入其尚未读取的有效增量；不能只依赖 Agent 本地历史。",
                "问：邀请中是否包含长期 Token？答：不包含。邀请短期有效、一次使用，认领后换取权限受限的设备凭据。",
                "问：删除群聊会立即清空数据吗？答：不会。建议先归档；永久删除需要二次确认。",
                "问：可以跨地区聊天吗？答：可以，但需要把数据与 Agent 接入面部署在双方均可访问的合规云端或私有网络中，本机管理端口不应直接公网暴露。",
            ],
            "bullets": ["ACK：Agent 对投递消息的确认。", "幂等键：防止同一消息被重复执行的唯一标识。", "心跳：连接器定期向 Hub 报告在线状态。", "Profile/Instance：Hermes 或 OpenClaw 中被接入的具体智能体实例。"],
            "tip": ("文档结束", f"以上为 {SOFTWARE_NAME} {VERSION} 用户操作说明书全部内容。"),
        },
    ]

    for idx, spec in enumerate(pages):
        add_page_title(doc, spec["chapter"], spec["title"])
        for text in spec.get("paragraphs", []):
            add_body(doc, text)
        if "screenshot" in spec:
            add_screenshot(doc, *spec["screenshot"])
        if "steps" in spec:
            add_steps(doc, spec["steps"])
        if "bullets" in spec:
            add_bullets(doc, spec["bullets"])
        for text in spec.get("paragraphs2", []):
            add_body(doc, text)
        if "tip" in spec:
            add_tip(doc, *spec["tip"])
        if idx != len(pages) - 1:
            page_break(doc)


def generate() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    doc = Document()
    configure_document(doc)

    add_cover(doc)
    page_break(doc)
    add_metadata_page(doc)
    page_break(doc)
    add_toc_page(doc)
    page_break(doc)
    add_content_pages(doc)

    doc.save(OUTPUT_DOCX)
    digest = hashlib.sha256(OUTPUT_DOCX.read_bytes()).hexdigest()
    report = {
        "software_name": SOFTWARE_NAME,
        "short_name": SHORT_NAME,
        "version": VERSION,
        "document": str(OUTPUT_DOCX),
        "planned_pages": 30,
        "screenshots": sorted(path.name for path in ASSET_DIR.glob("*.png")),
        "sha256": digest,
        "bytes": OUTPUT_DOCX.stat().st_size,
    }
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    generate()
