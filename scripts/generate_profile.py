#!/usr/bin/env python3
"""根据 GitHub 公开资料生成个人主页 README.md（仅使用标准库）。

用法:
    GITHUB_TOKEN=... python scripts/generate_profile.py --login <用户名> --output README.md

令牌可省略（匿名请求限额较低）；在 GitHub Actions 中会自动使用仓库的 GITHUB_TOKEN。
"""
from __future__ import annotations

import argparse
import html
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterable, List, Optional

API = "https://api.github.com"
USER_AGENT = "profile-readme-generator/1.0"


class GitHubError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _request(path: str, token: Optional[str] = None, method: str = "GET",
             body: Optional[Dict[str, Any]] = None, accept: str = "application/vnd.github+json",
             timeout: int = 30) -> Any:
    url = path if path.startswith("http") else API + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            if "json" in ctype:
                return json.loads(raw.decode("utf-8"))
            return raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            payload = json.loads(e.read().decode("utf-8", "replace"))
            detail = payload.get("message", "")
        except Exception:
            pass
        if e.code == 403 and "rate limit" in detail.lower():
            raise GitHubError(e.code, "GitHub API 触发速率限制（匿名 60 次/小时），请配置 GITHUB_TOKEN 后重试") from None
        raise GitHubError(e.code, f"GitHub API 返回 {e.code}: {detail or e.reason}") from None
    except urllib.error.URLError as e:
        raise GitHubError(0, f"无法连接 GitHub API：{e.reason}") from None


def _paged(path: str, token: Optional[str], max_pages: int = 3) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    sep = "&" if "?" in path else "?"
    for page in range(1, max_pages + 1):
        chunk = _request(f"{path}{sep}per_page=100&page={page}", token)
        if not isinstance(chunk, list) or not chunk:
            break
        items.extend(chunk)
        if len(chunk) < 100:
            break
    return items


def fetch_public_data(login: Optional[str], token: Optional[str]) -> Dict[str, Any]:
    """拉取用户资料、公开仓库与语言统计。login 为空时使用当前令牌对应的用户。"""
    if login:
        user = _request("/users/" + urllib.parse.quote(login), token)
    else:
        if not token:
            raise GitHubError(0, "未指定 --login 时必须提供 GITHUB_TOKEN")
        user = _request("/user", token)
    real_login = user["login"]

    repos = _paged(f"/users/{urllib.parse.quote(real_login)}/repos?type=owner&sort=pushed", token)

    # 语言统计：对最近活跃的非 fork 仓库调用 languages 接口，失败时退回 language 字段计数
    language_bytes: Dict[str, int] = {}
    language_repo_count: Dict[str, int] = {}
    candidates = [r for r in repos if not r.get("fork")]
    candidates.sort(key=lambda r: r.get("pushed_at") or "", reverse=True)
    for repo in candidates[:12]:
        if not repo.get("language"):
            continue
        try:
            langs = _request(f"/repos/{repo['full_name']}/languages", token)
            if isinstance(langs, dict) and langs:
                for name, size in langs.items():
                    language_bytes[name] = language_bytes.get(name, 0) + int(size)
                continue
        except GitHubError:
            pass
        language_repo_count[repo["language"]] = language_repo_count.get(repo["language"], 0) + 1

    return {
        "user": user,
        "repos": repos,
        "language_bytes": language_bytes,
        "language_repo_count": language_repo_count,
    }


def _esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").split())


def _cell(value: Any) -> str:
    return _one_line(value).replace("|", "\\|")


def _fmt_date(value: Optional[str]) -> str:
    return (value or "")[:10]


def _language_table(language_bytes: Dict[str, int], language_repo_count: Dict[str, int]) -> str:
    if language_bytes:
        total = sum(language_bytes.values()) or 1
        rows = sorted(language_bytes.items(), key=lambda kv: kv[1], reverse=True)[:8]
        lines = ["| 语言 | 占比 | 分布 |", "| --- | ---: | --- |"]
        for name, size in rows:
            pct = size / total * 100
            filled = max(1, min(20, round(pct / 5)))
            bar = "█" * filled + "░" * (20 - filled)
            lines.append(f"| {_cell(name)} | {pct:.1f}% | `{bar}` |")
        return "\n".join(lines)
    if language_repo_count:
        total = sum(language_repo_count.values()) or 1
        rows = sorted(language_repo_count.items(), key=lambda kv: kv[1], reverse=True)[:8]
        lines = ["| 语言 | 仓库数 | 占比 |", "| --- | ---: | ---: |"]
        for name, count in rows:
            lines.append(f"| {_cell(name)} | {count} | {count / total * 100:.1f}% |")
        return "\n".join(lines)
    return ""


def _featured_repos(repos: List[Dict[str, Any]], login: str, limit: int = 6) -> List[Dict[str, Any]]:
    # 排除与用户名同名的个人主页仓库本身
    candidates = [
        r for r in repos
        if not ((r.get("owner") or {}).get("login", "").lower() == login.lower() and r.get("name", "").lower() == login.lower())
    ]
    if not candidates:
        return []
    candidates.sort(
        key=lambda r: (
            not r.get("fork", False),
            r.get("stargazers_count", 0),
            r.get("forks_count", 0),
            r.get("pushed_at") or "",
        ),
        reverse=True,
    )
    return candidates[:limit]


def render_profile(data: Dict[str, Any]) -> str:
    user = data["user"]
    repos: List[Dict[str, Any]] = data.get("repos") or []
    login = user["login"]
    name = _one_line(user.get("name") or login)
    bio = _one_line(user.get("bio") or "")
    location = _one_line(user.get("location") or "")
    company = _one_line(user.get("company") or "")
    blog = _one_line(user.get("blog") or "")
    twitter = _one_line(user.get("twitter_username") or "")
    followers = int(user.get("followers") or 0)
    following = int(user.get("following") or 0)
    public_repos = int(user.get("public_repos") or len(repos))
    created = _fmt_date(user.get("created_at"))
    profile_url = user.get("html_url") or f"https://github.com/{login}"
    avatar = user.get("avatar_url") or f"https://github.com/{login}.png"
    tagline = bio or "欢迎来到我的 GitHub 主页，这里记录我的代码与项目。"

    own_repos = [r for r in repos if not r.get("fork")]
    total_stars = sum(int(r.get("stargazers_count") or 0) for r in own_repos)
    featured = _featured_repos(repos, login)
    lang_table = _language_table(data.get("language_bytes") or {}, data.get("language_repo_count") or {})

    out: List[str] = []
    out.append('<div align="center">')
    out.append("")
    out.append(f'  <img src="{_esc(avatar)}" width="112" height="112" alt="{_esc(name)}" />')
    out.append("")
    out.append(f"  <h1>你好，我是 {_esc(name)} 👋</h1>")
    out.append("")
    out.append(f"  <p>{_esc(tagline)}</p>")
    out.append("")
    out.append("  <p>")
    out.append(
        f'    <a href="{_esc(profile_url)}"><img src="https://img.shields.io/badge/GitHub-{_esc(login)}-181717?style=flat-square&amp;logo=github" alt="GitHub" /></a>'
    )
    out.append(
        f'    <img src="https://img.shields.io/badge/Followers-{followers}-2ea44f?style=flat-square&amp;logo=github" alt="Followers" />'
    )
    out.append(
        f'    <img src="https://img.shields.io/badge/Repositories-{public_repos}-0969da?style=flat-square&amp;logo=github" alt="Repositories" />'
    )
    out.append(f'    <img src="https://img.shields.io/badge/Joined-{_esc(created)}-8250df?style=flat-square" alt="Joined" />')
    out.append("  </p>")
    out.append("")
    out.append("</div>")
    out.append("")

    # 关于我
    out.append("## 关于我")
    out.append("")
    about: List[str] = []
    if location:
        about.append(f"- 📍 所在地：{_esc(location)}")
    if company:
        about.append(f"- 🏢 {_esc(company)}")
    if blog:
        blog_url = blog if blog.startswith("http") else "https://" + blog
        about.append(f"- 🔗 主页：[{_esc(blog)}]({_esc(blog_url)})")
    if twitter:
        about.append(f"- 🐦 X / Twitter：@{_esc(twitter)}")
    if created:
        about.append(f"- ⏳ 加入 GitHub：{_esc(created)}")
    if not about:
        about.append("- 刚刚开始建设我的 GitHub 主页，欢迎交流与 Star ⭐。")
    out.extend(about)
    out.append("")

    # GitHub 数据
    out.append("## GitHub 数据")
    out.append("")
    out.append("| 公开仓库 | 获得 Star | 关注者 | 正在关注 |")
    out.append("| :---: | :---: | :---: | :---: |")
    out.append(f"| {public_repos} | {total_stars} | {followers} | {following} |")
    out.append("")

    # 技术栈
    out.append("## 技术栈")
    out.append("")
    if lang_table:
        out.extend(lang_table.splitlines())
    elif public_repos > 0:
        out.append("仓库尚未添加代码语言信息，完善后会在这里自动统计。")
    else:
        out.append("还没有公开代码仓库，第一个项目发布后会在这里自动统计语言分布。")
    out.append("")

    # 精选项目
    out.append("## 精选项目")
    out.append("")
    if featured:
        for repo in featured:
            repo_name = repo.get("name", "")
            repo_url = repo.get("html_url", "")
            desc = _one_line(repo.get("description") or "暂无描述")
            language = _one_line(repo.get("language") or "")
            stars = int(repo.get("stargazers_count") or 0)
            forks = int(repo.get("forks_count") or 0)
            pushed = _fmt_date(repo.get("pushed_at"))
            out.append(f"### [{_esc(repo_name)}]({_esc(repo_url)})")
            out.append("")
            out.append(f"> {_esc(desc)}")
            out.append("")
            meta: List[str] = []
            if repo.get("fork"):
                meta.append("Fork")
            if language:
                meta.append(f"`{language}`")
            meta.append(f"⭐ {stars}")
            meta.append(f"🍴 {forks}")
            if pushed:
                meta.append(f"最近更新 {pushed}")
            out.append(" · ".join(meta))
            out.append("")
    else:
        out.append("还没有公开项目，第一个项目发布后会显示在这里。")
        out.append("")

    # 联系我
    out.append("## 联系我")
    out.append("")
    contacts: List[str] = []
    if blog:
        blog_url = blog if blog.startswith("http") else "https://" + blog
        contacts.append(f"- 个人主页：[{_esc(blog)}]({_esc(blog_url)})")
    contacts.append(f"- GitHub：[@{login}]({profile_url})")
    contacts.append("- 欢迎 Star、Fork 或提交 Issue 交流。")
    out.extend(contacts)
    out.append("")
    out.append("---")
    out.append("")
    out.append('<div align="center"><sub>本页由 GitHub 公开资料生成并自动更新</sub></div>')
    out.append("")
    return "\n".join(out)


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="根据 GitHub 公开资料生成个人主页 README.md")
    parser.add_argument("--login", help="GitHub 用户名；省略时使用令牌对应的登录用户")
    parser.add_argument("--output", default="README.md", help="输出文件路径（默认 README.md）")
    parser.add_argument("--data-dir", help="可选：从本地 JSON 读取数据（用于离线预览），需包含 user.json、repos.json 等")
    args = parser.parse_args(list(argv) if argv is not None else None)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None

    try:
        if args.data_dir:
            def load(name: str) -> Any:
                p = os.path.join(args.data_dir, name)
                if not os.path.exists(p):
                    return {} if name != "repos.json" else []
                with open(p, encoding="utf-8") as f:
                    return json.load(f)
            data = {
                "user": load("user.json"),
                "repos": load("repos.json"),
                "language_bytes": load("languages.json"),
                "language_repo_count": {},
            }
        else:
            data = fetch_public_data(args.login, token)
    except GitHubError as e:
        print(f"生成失败：{e.message}", file=sys.stderr)
        return 1

    markdown = render_profile(data)
    with open(args.output, "w", encoding="utf-8", newline="\n") as f:
        f.write(markdown)

    user = data["user"]
    print(f"已生成 {args.output}：{user.get('login')} | 仓库 {len(data.get('repos') or [])} 个 | {len(markdown)} 字符")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
