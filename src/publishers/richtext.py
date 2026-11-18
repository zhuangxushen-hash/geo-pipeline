"""轻量 Markdown → 富文本 HTML 转换（为百家号 article/publish 接口准备）。

百家号「发布图文」接口的 content 参数要求富文本（HTML），而我们库里存的是 Markdown。
这里不引第三方依赖，只覆盖软文实际用到的语法：标题、段落、加粗、强调、
无序/有序列表、引用、分隔线、链接。

注意：不做 HTML 转义的反转（输入是可信的自家内容），但会转义裸 `&`、`<`、`>`
中确实属于文本的那些，避免破坏标签。实际软文里这几个符号极少，影响可忽略。
"""
import html
import re


def _inline(s: str) -> str:
    """行内语法：加粗 / 斜体 / 行内代码 / 链接。"""
    s = html.escape(s, quote=False)
    s = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", r'<img src="\2" alt="\1"/>', s)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return s


def md_to_html(md: str) -> str:
    """Markdown 转 HTML。列表/段落按块处理，未识别的行一律按段落输出。"""
    md = (md or "").replace("\r\n", "\n").strip()
    if not md:
        return ""
    lines = md.split("\n")
    out = []
    para = []
    in_ul = in_ol = False

    def close_list():
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    def flush_para():
        if para:
            out.append("<p>" + _inline(" ".join(para).strip()) + "</p>")
            para.clear()

    for raw in lines:
        line = raw.strip()
        if not line:
            flush_para()
            close_list()
            continue
        # 分隔线
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", line):
            flush_para()
            close_list()
            continue
        # 标题
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            flush_para()
            close_list()
            lvl = min(len(m.group(1)), 4)   # 正文里 h5/h6 无意义，压到 h4
            out.append(f"<h{lvl}>{_inline(m.group(2).strip())}</h{lvl}>")
            continue
        # 引用
        if line.startswith(">"):
            flush_para()
            close_list()
            out.append("<blockquote><p>" + _inline(line.lstrip("> ").strip()) + "</p></blockquote>")
            continue
        # 无序列表
        m = re.match(r"^[-*+]\s+(.*)$", line)
        if m:
            flush_para()
            if in_ol:
                close_list()
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append("<li>" + _inline(m.group(1).strip()) + "</li>")
            continue
        # 有序列表
        m = re.match(r"^\d+[.)]\s+(.*)$", line)
        if m:
            flush_para()
            if in_ul:
                close_list()
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append("<li>" + _inline(m.group(1).strip()) + "</li>")
            continue
        # 普通段落（table 行、元信息行等直接按段落处理）
        close_list()
        para.append(line)

    flush_para()
    close_list()
    return "\n".join(out)


def strip_md(md: str) -> str:
    """去掉 Markdown 标记，得到纯文本（用于字数统计、标题提取）。"""
    s = re.sub(r"^#{1,6}\s+", "", md or "", flags=re.M)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"^[-*+]\s+", "", s, flags=re.M)
    return s.strip()
