"""Anonymous, read-only Bangumi HTTP requests. No MCP dependency lives here."""

import json
from datetime import datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

BASE_URL = "https://api.bgm.tv"
USER_AGENT = "aauu315-bangumi-agent/0.1 (https://github.com/aauu315)"
TIMEOUT_SECONDS = 20


class BangumiApiError(Exception):
    """A request failed or Bangumi returned an unexpected response."""


class _NoAuthRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise BangumiApiError("携带可选凭据的请求发生重定向，已停止转发")


def _redact_token(value: Any, token: str | None) -> Any:
    if not token:
        return value
    if isinstance(value, str):
        return value.replace(token, "[REDACTED]")
    if isinstance(value, list):
        return [_redact_token(v, token) for v in value]
    if isinstance(value, dict):
        return {k: _redact_token(v, token) for k, v in value.items()}
    return value


def _request_any(path: str, *, body: dict | None = None, token: str | None = None):
    payload = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    request = Request(
        BASE_URL + path,
        data=payload,
        headers=headers,
        method="POST" if payload is not None else "GET",
    )
    try:
        if token:
            with build_opener(_NoAuthRedirect()).open(request, timeout=TIMEOUT_SECONDS) as response:
                if response.status != 200:
                    raise BangumiApiError(f"Bangumi 返回 HTTP {response.status}")
                result = json.load(response)
        else:
            with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                if response.status != 200:
                    raise BangumiApiError(f"Bangumi 返回 HTTP {response.status}")
                result = json.load(response)
    except HTTPError as exc:
        code = exc.code
        exc.close()
        if token:
            raise BangumiApiError(f"Bangumi 返回 HTTP {code}") from None
        raise BangumiApiError(f"Bangumi 返回 HTTP {code}") from exc
    except BangumiApiError:
        raise
    except (URLError, TimeoutError, OSError) as exc:
        if token:
            raise BangumiApiError("连接 Bangumi 失败或超时") from None
        raise BangumiApiError("连接 Bangumi 失败或超时") from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        if token:
            raise BangumiApiError("Bangumi 返回的内容不是有效 JSON") from None
        raise BangumiApiError("Bangumi 返回的内容不是有效 JSON") from exc
    return _redact_token(result, token)


def _request_json(path: str, *, body: dict | None = None, token: str | None = None) -> dict:
    result = _request_any(path, body=body, token=token)
    if not isinstance(result, dict):
        raise BangumiApiError("Bangumi 返回的数据格式不符合预期")
    return result


def _request_list(path: str) -> list:
    """For endpoints that answer with a bare JSON array of objects."""
    result = _request_any(path)
    if not isinstance(result, list) or not all(isinstance(row, dict) for row in result):
        raise BangumiApiError("Bangumi 返回的数据格式不符合预期")
    return result


def _positive_id(value, name: str) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} 必须是正整数")


def _window(rows: list, limit: int, offset: int, maximum: int) -> dict:
    """Cut an unpaged API list down to one page, so a model never receives all of it."""
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError(f"limit 必须是 1 到 {maximum} 的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    next_offset = offset + limit
    return {"total": len(rows), "limit": limit, "offset": offset, "data": rows[offset:next_offset],
            "next_offset": next_offset if next_offset < len(rows) else None}


def _normalize_meta_tags(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [tag.strip() for tag in raw if isinstance(tag, str) and tag.strip()]


def _normalize_tags(raw, *, limit: int) -> list[dict]:
    if not isinstance(raw, list):
        return []
    tags: list[dict] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        count = row.get("count")
        tags.append({"name": name.strip(), "count": count if type(count) is int and count >= 0 else 0})
        if len(tags) >= limit:
            break
    return tags


def search_subjects(keyword: str, limit: int = 10, offset: int = 0) -> dict:
    """按关键词搜索公开的 Bangumi 条目，返回一页候选。

    适用于用户提供作品名称或关键词、尚不知道条目 ID 的情况。
    keyword：搜索关键词，不能是空白。
    limit：本次最多返回多少条，范围 1～20，默认 10。
    offset：跳过的记录数，必须非负，默认 0；不是页码。

    返回 total、limit、offset 和 data。
    data 中每项包含 id、name、name_cn、type、meta_tags（维基维护标签）、
    tags（带计数的用户标签，最多前 10 个）和 url。
    搜索可能返回同名作品及不同类型条目，应结合名称和类型
    确认目标；无法确定时询问用户，再用 get_subject 查询详情。
    本工具只读，无需账户凭据，不修改收藏。
    """
    if not isinstance(keyword, str) or not keyword.strip():
        raise ValueError("keyword 不能为空")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit 必须是 1 到 20 的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    path = "/v0/search/subjects?" + urlencode({"limit": limit, "offset": offset})
    result = _request_json(path, body={"keyword": keyword.strip()})
    data = result.get("data")
    if not isinstance(data, list) or type(result.get("total")) is not int:
        raise BangumiApiError("搜索响应缺少 data 或 total")
    subjects = []
    for item in data:
        if not isinstance(item, dict) or type(item.get("id")) is not int:
            raise BangumiApiError("搜索响应包含无效条目")
        subjects.append({
            "id": item["id"],
            "name": item.get("name"),
            "name_cn": item.get("name_cn"),
            "type": item.get("type"),
            "meta_tags": _normalize_meta_tags(item.get("meta_tags")),
            "tags": _normalize_tags(item.get("tags"), limit=10),
            "url": f"https://bgm.tv/subject/{item['id']}",
        })
    return {"total": result["total"], "limit": limit, "offset": offset, "data": subjects}


def get_subject(subject_id: int) -> dict:
    """按 Bangumi 条目 ID 查询公开详情。

    subject_id：正整数条目 ID，应来自搜索结果或明确的条目链接，
    不能使用章节 ID、集数或搜索结果的数组下标代替。

    返回名称、类型、简介、日期、集数、评分、排名、图片、meta_tags（维基维护标签）、
    tags（带计数的用户标签，最多前 20 个）和条目链接等字段；部分字段可能为空。
    eps 和 total_episodes 是作品信息，不是本人的观看进度。
    本工具只读，无需账户凭据，不查询或修改个人收藏。
    条目不存在或请求失败时返回工具错误，不能当作查询成功。
    """
    if type(subject_id) is not int or subject_id <= 0:
        raise ValueError("subject_id 必须是正整数")
    item = _request_json(f"/v0/subjects/{subject_id}")
    if item.get("id") != subject_id or not isinstance(item.get("name"), str) or not item["name"]:
        raise BangumiApiError("详情响应中的条目 ID 或名称不符合预期")
    fields = (
        "id", "name", "name_cn", "type", "summary", "date",
        "eps", "volumes", "total_episodes", "rating", "rank", "images",
    )
    return {
        **{key: item.get(key) for key in fields},
        "meta_tags": _normalize_meta_tags(item.get("meta_tags")),
        "tags": _normalize_tags(item.get("tags"), limit=20),
        "url": f"https://bgm.tv/subject/{subject_id}",
    }


def get_episodes(subject_id: int, limit: int = 40, offset: int = 0, episode_type:int|None = None) -> dict:
    if type(subject_id) is not int or subject_id <= 0:
                raise ValueError("subject_id 必须是非负整数")
    if type(limit) is not int or not 1 <= limit <= 40:
            raise ValueError("limit 必须是 1 到 40 的整数")
    if type(offset) is not int or offset < 0:
            raise ValueError("offset 必须是非负整数")
    params = {
    "subject_id": subject_id,
    "limit": limit,
    "offset": offset,
    }

    if episode_type is not None:
        if type(episode_type) is not int or episode_type not in range(7):
            raise ValueError("episode_type 必须是 0 到 6 的整数")
        params["type"] = episode_type

    path = "/v0/episodes?" + urlencode(params)
    result = _request_json(path)
    data = result.get("data")
    total = result.get("total")
    if not isinstance(data, list):
            raise BangumiApiError("章节响应缺少 data 或 total")
    if not isinstance(total, int) or total < 0:
            raise BangumiApiError("total不存在或小于零")
    for item in data:
            if not isinstance(item, dict) or type(item.get("id")) is not int:
                raise BangumiApiError("搜索响应包含无效条目")
    return {"total": total, "limit": limit, "offset": offset, "data": data}

def get_all_episodes(
    subject_id: int,
    episode_type: int | None = None,
    limit: int = 20,
    max_pages: int = 5,
) -> dict:
    if type(max_pages) is not int or max_pages <= 0:
        raise ValueError("max_pages 必须是正整数")

    offset = 0
    items = []
    total = None
    complete = False
    stop_reason = "page_limit"
    error = None

    for _ in range(max_pages):
        try:
            result = get_episodes(
                subject_id,
                limit=limit,
                offset=offset,
                episode_type=episode_type,
            )
        except BangumiApiError as exc:
            stop_reason = "request_failed"
            error = str(exc)
            break

        page_total = result["total"]
        current = result["data"]
        total = page_total

        items.extend(current)
        offset += len(current)

        if offset >= page_total:
            complete = True
            stop_reason = "completed"
            break

        if not current:
            stop_reason = "unexpected_empty_page"
            break

    return {
        "data": items,
        "total": total,
        "complete": complete,
        "next_offset": None if complete else offset,
        "stop_reason": stop_reason,
        "error": error,
    }


def list_episodes(subject_id: int, limit: int = 40, offset: int = 0, episode_type: int | None = 0,
                  include_summary: bool = False) -> dict:
    """get_episodes with only the fields a model needs; summaries are opt-in."""
    page = get_episodes(subject_id, limit, offset, episode_type)

    def convert(row):
        item = {"episode_id": row["id"], "sort": row.get("sort"), "ep": row.get("ep"),
                "episode_type": row.get("type"), "name": row.get("name"), "name_cn": row.get("name_cn"),
                "airdate": row.get("airdate"), "duration": row.get("duration")}
        return {**item, "summary": row.get("desc")} if include_summary else item

    next_offset = offset + len(page["data"])
    return {**page, "data": [convert(row) for row in page["data"]],
            "next_offset": next_offset if next_offset < page["total"] else None}


def _today_weekday() -> int:
    return datetime.now().isoweekday()


def get_calendar(weekday: int | None = None) -> dict:
    """One day of the airing calendar; 1 is Monday, None means today on this computer."""
    if weekday is None:
        weekday = _today_weekday()
    if type(weekday) is not int or not 1 <= weekday <= 7:
        raise ValueError("weekday 必须是 1（星期一）到 7（星期日）的整数")
    for day in _request_list("/calendar"):
        info = day.get("weekday")
        if isinstance(info, dict) and info.get("id") == weekday:
            items = day.get("items")
            if not isinstance(items, list):
                break
            return {"weekday": weekday, "weekday_cn": info.get("cn"), "total": len(items), "data": [{
                "subject_id": row.get("id"), "name": row.get("name"), "name_cn": row.get("name_cn"),
                "air_date": row.get("air_date"), "score": (row.get("rating") or {}).get("score"),
                "url": f"https://bgm.tv/subject/{row.get('id')}",
            } for row in items if isinstance(row, dict)]}
    raise BangumiApiError("放送表响应缺少所请求的星期")


def get_subject_characters(subject_id: int, limit: int = 20, offset: int = 0) -> dict:
    """Characters of a subject and who voices them, in the order the site returns."""
    _positive_id(subject_id, "subject_id")
    rows = [{"character_id": row.get("id"), "name": row.get("name"), "relation": row.get("relation"),
             "actors": [{"person_id": actor.get("id"), "name": actor.get("name")}
                        for actor in row.get("actors") or [] if isinstance(actor, dict)]}
            for row in _request_list(f"/v0/subjects/{subject_id}/characters")]
    return _window(rows, limit, offset, 50)


def get_subject_persons(subject_id: int, relation: str | None = None, limit: int = 30,
                        offset: int = 0) -> dict:
    """Staff of a subject. A long-running show can list hundreds, so relation narrows it."""
    _positive_id(subject_id, "subject_id")
    rows = [{"person_id": row.get("id"), "name": row.get("name"), "relation": row.get("relation"),
             "eps": row.get("eps") or None}
            for row in _request_list(f"/v0/subjects/{subject_id}/persons")]
    if relation is not None:
        rows = [row for row in rows if relation in (row["relation"] or "")]
    return _window(rows, limit, offset, 50)


def get_subject_relations(subject_id: int) -> dict:
    """Sequels, prequels, spin-offs and other subjects linked to this one."""
    _positive_id(subject_id, "subject_id")
    rows = [{"subject_id": row.get("id"), "name": row.get("name"), "name_cn": row.get("name_cn"),
             "relation": row.get("relation"), "type": row.get("type"),
             "url": f"https://bgm.tv/subject/{row.get('id')}"}
            for row in _request_list(f"/v0/subjects/{subject_id}/subjects")]
    return {"total": len(rows), "data": rows}


def _short_text(value, limit: int = 160) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text if len(text) <= limit else text[:limit] + "…"


def _infobox_name_cn(infobox) -> str:
    """Extract Simplified Chinese name from Bangumi wiki infobox when present."""
    if not isinstance(infobox, list):
        return ""
    for entry in infobox:
        if not isinstance(entry, dict):
            continue
        if entry.get("key") in ("简体中文名", "中文名"):
            val = entry.get("value")
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, dict) and isinstance(item.get("v"), str) and item["v"].strip():
                        return item["v"].strip()
    return ""


def browse_subjects(
    subject_type: int = 2,
    cat: int | None = None,
    sort: str | None = None,
    year: int | None = None,
    month: int | None = None,
    platform: str | None = None,
    series: bool | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict:
    """按条件浏览公开条目（GET /v0/subjects），适合按类型、年份/月份、排序筛选作品。"""
    if type(subject_type) is not int or subject_type not in (1, 2, 3, 4, 6):
        raise ValueError("subject_type 必须是 1书籍、2动画、3音乐、4游戏、6三次元之一")
    if cat is not None and (type(cat) is not int or cat < 0):
        raise ValueError("cat 必须是非负整数")
    if sort is not None and sort not in ("date", "rank"):
        raise ValueError("sort 只能是 date 或 rank")
    if year is not None and (type(year) is not int or not 1900 <= year <= 2100):
        raise ValueError("year 必须是 1900 到 2100 的整数")
    if month is not None and (type(month) is not int or not 1 <= month <= 12):
        raise ValueError("month 必须是 1 到 12 的整数")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit 必须是 1 到 20 的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")

    params: dict[str, object] = {"type": subject_type, "limit": limit, "offset": offset}
    if cat is not None:
        params["cat"] = cat
    if sort is not None:
        params["sort"] = sort
    if year is not None:
        params["year"] = year
    if month is not None:
        params["month"] = month
    if isinstance(platform, str) and platform.strip():
        params["platform"] = platform.strip()
    if series is not None:
        params["series"] = "true" if series else "false"

    result = _request_json("/v0/subjects?" + urlencode(params))
    data = result.get("data")
    total = result.get("total")
    if not isinstance(data, list) or type(total) is not int:
        raise BangumiApiError("浏览条目响应缺少 data 或 total")
    rows = []
    for item in data:
        if not isinstance(item, dict) or type(item.get("id")) is not int:
            raise BangumiApiError("浏览条目响应包含无效条目")
        raw_rating = item.get("rating")
        rating: dict = raw_rating if isinstance(raw_rating, dict) else {}
        rows.append({
            "id": item["id"],
            "name": item.get("name"),
            "name_cn": item.get("name_cn"),
            "type": item.get("type"),
            "date": item.get("date"),
            "score": rating.get("score"),
            "rank": rating.get("rank") if rating.get("rank") is not None else item.get("rank"),
            "meta_tags": _normalize_meta_tags(item.get("meta_tags")),
            "tags": _normalize_tags(item.get("tags"), limit=10),
            "url": f"https://bgm.tv/subject/{item['id']}",
        })
    next_offset = offset + len(rows)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_offset": next_offset if next_offset < total else None,
        "data": rows,
    }


def search_characters(keyword: str, limit: int = 10, offset: int = 0) -> dict:
    """按关键词搜索角色（POST /v0/search/characters）。"""
    if not isinstance(keyword, str) or not keyword.strip():
        raise ValueError("keyword 不能为空")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit 必须是 1 到 20 的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    path = "/v0/search/characters?" + urlencode({"limit": limit, "offset": offset})
    result = _request_json(path, body={"keyword": keyword.strip()})
    data = result.get("data")
    total = result.get("total")
    if not isinstance(data, list) or type(total) is not int:
        raise BangumiApiError("角色搜索响应缺少 data 或 total")
    rows = []
    for item in data:
        if not isinstance(item, dict) or type(item.get("id")) is not int:
            raise BangumiApiError("角色搜索响应包含无效角色")
        rows.append({
            "character_id": item["id"],
            "name": item.get("name"),
            "name_cn": _infobox_name_cn(item.get("infobox")),
            "type": item.get("type"),
            "summary": _short_text(item.get("summary")),
            "url": f"https://bgm.tv/character/{item['id']}",
        })
    next_offset = offset + len(rows)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_offset": next_offset if next_offset < total else None,
        "data": rows,
    }


def get_character(character_id: int) -> dict:
    """按角色 ID 查询角色详情（GET /v0/characters/{character_id}）。"""
    _positive_id(character_id, "character_id")
    item = _request_json(f"/v0/characters/{character_id}")
    if item.get("id") != character_id or not isinstance(item.get("name"), str) or not item["name"]:
        raise BangumiApiError("角色详情响应中的 ID 或名称不符合预期")
    fields = ("name", "type", "summary", "gender", "birth_year", "birth_mon", "birth_day", "blood_type")
    return {
        "character_id": character_id,
        "name_cn": _infobox_name_cn(item.get("infobox")),
        **{key: item.get(key) for key in fields},
        "url": f"https://bgm.tv/character/{character_id}",
    }


def get_character_subjects(character_id: int, limit: int = 20, offset: int = 0) -> dict:
    """查询角色出场或关联的作品（GET /v0/characters/{character_id}/subjects）。"""
    _positive_id(character_id, "character_id")
    rows = [{
        "subject_id": row.get("id"),
        "name": row.get("name"),
        "name_cn": row.get("name_cn"),
        "staff": row.get("staff"),
        "url": f"https://bgm.tv/subject/{row.get('id')}",
    } for row in _request_list(f"/v0/characters/{character_id}/subjects")]
    return _window(rows, limit, offset, 50)


def get_character_persons(character_id: int, limit: int = 20, offset: int = 0) -> dict:
    """查询角色的配音演员或关联人物（GET /v0/characters/{character_id}/persons）。"""
    _positive_id(character_id, "character_id")
    rows = [{
        "person_id": row.get("id"),
        "name": row.get("name"),
        "subject_id": row.get("subject_id"),
        "subject_name": row.get("subject_name"),
        "subject_name_cn": row.get("subject_name_cn"),
        "staff": row.get("staff"),
        "url": f"https://bgm.tv/person/{row.get('id')}",
    } for row in _request_list(f"/v0/characters/{character_id}/persons")]
    return _window(rows, limit, offset, 50)


def search_persons(keyword: str, career: list[str] | None = None, limit: int = 10, offset: int = 0) -> dict:
    """按关键词搜索人物/声优/制作公司（POST /v0/search/persons）。"""
    if not isinstance(keyword, str) or not keyword.strip():
        raise ValueError("keyword 不能为空")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit 必须是 1 到 20 的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    body: dict[str, object] = {"keyword": keyword.strip()}
    if career is not None:
        cleaned = [c.strip() for c in career if isinstance(c, str) and c.strip()]
        if cleaned:
            body["filter"] = {"career": cleaned}
    path = "/v0/search/persons?" + urlencode({"limit": limit, "offset": offset})
    result = _request_json(path, body=body)
    data = result.get("data")
    total = result.get("total")
    if not isinstance(data, list) or type(total) is not int:
        raise BangumiApiError("人物搜索响应缺少 data 或 total")
    rows = []
    for item in data:
        if not isinstance(item, dict) or type(item.get("id")) is not int:
            raise BangumiApiError("人物搜索响应包含无效人物")
        rows.append({
            "person_id": item["id"],
            "name": item.get("name"),
            "name_cn": _infobox_name_cn(item.get("infobox")),
            "type": item.get("type"),
            "career": item.get("career") if isinstance(item.get("career"), list) else [],
            "summary": _short_text(item.get("short_summary") or item.get("summary")),
            "url": f"https://bgm.tv/person/{item['id']}",
        })
    next_offset = offset + len(rows)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_offset": next_offset if next_offset < total else None,
        "data": rows,
    }


def get_person(person_id: int) -> dict:
    """按人物 ID 查询声优/制作人/公司详情（GET /v0/persons/{person_id}）。"""
    _positive_id(person_id, "person_id")
    item = _request_json(f"/v0/persons/{person_id}")
    if item.get("id") != person_id or not isinstance(item.get("name"), str) or not item["name"]:
        raise BangumiApiError("人物详情响应中的 ID 或名称不符合预期")
    fields = ("name", "type", "career", "summary", "gender", "birth_year", "birth_mon", "birth_day")
    return {
        "person_id": person_id,
        "name_cn": _infobox_name_cn(item.get("infobox")),
        **{key: item.get(key) for key in fields},
        "url": f"https://bgm.tv/person/{person_id}",
    }


def get_person_subjects(person_id: int, limit: int = 20, offset: int = 0) -> dict:
    """查询人物参与的作品（GET /v0/persons/{person_id}/subjects）。"""
    _positive_id(person_id, "person_id")
    rows = [{
        "subject_id": row.get("id"),
        "name": row.get("name"),
        "name_cn": row.get("name_cn"),
        "staff": row.get("staff"),
        "url": f"https://bgm.tv/subject/{row.get('id')}",
    } for row in _request_list(f"/v0/persons/{person_id}/subjects")]
    return _window(rows, limit, offset, 50)


def get_person_characters(person_id: int, limit: int = 20, offset: int = 0) -> dict:
    """查询人物配音或关联的角色（GET /v0/persons/{person_id}/characters）。"""
    _positive_id(person_id, "person_id")
    rows = [{
        "character_id": row.get("id"),
        "name": row.get("name"),
        "subject_id": row.get("subject_id"),
        "subject_name": row.get("subject_name"),
        "subject_name_cn": row.get("subject_name_cn"),
        "staff": row.get("staff"),
        "url": f"https://bgm.tv/character/{row.get('id')}",
    } for row in _request_list(f"/v0/persons/{person_id}/characters")]
    return _window(rows, limit, offset, 50)


def _username(value) -> str:
    if not isinstance(value, str) or not value.strip() or "/" in value or "#" in value:
        raise ValueError("username 必须是非空用户名，不能包含 / 或 #")
    return value.strip()


def get_episode(episode_id: int, include_summary: bool = False) -> dict:
    """按单个章节 ID 查询详情（GET /v0/episodes/{episode_id}）。"""
    _positive_id(episode_id, "episode_id")
    item = _request_json(f"/v0/episodes/{episode_id}")
    if item.get("id") != episode_id:
        raise BangumiApiError("章节详情响应中的 ID 不符合预期")
    out: dict = {
        "episode_id": episode_id,
        "subject_id": item.get("subject_id"),
        "episode_type": item.get("type"),
        "sort": item.get("sort"),
        "ep": item.get("ep"),
        "name": item.get("name"),
        "name_cn": item.get("name_cn"),
        "airdate": item.get("airdate"),
        "duration": item.get("duration"),
        "comment_count": item.get("comment"),
        "url": f"https://bgm.tv/ep/{episode_id}",
    }
    if include_summary:
        out["summary"] = item.get("desc")
    return out


def get_user(username: str) -> dict:
    """查询指定用户的公开资料（GET /v0/users/{username}）。"""
    name = _username(username)
    item = _request_json(f"/v0/users/{quote(name, safe='')}")
    if not isinstance(item.get("id"), int) or not isinstance(item.get("username"), str):
        raise BangumiApiError("用户资料响应缺少 id 或 username")
    return {
        "id": item["id"],
        "username": item["username"],
        "nickname": item.get("nickname"),
        "user_group": item.get("user_group"),
        "sign": item.get("sign"),
        "url": f"https://bgm.tv/user/{item['username']}",
    }


def get_user_collections(
    username: str,
    subject_type: int | None = None,
    collection_type: int | None = None,
    limit: int = 20,
    offset: int = 0,
    include_comment: bool = False,
    *,
    token: str | None = None,
) -> dict[str, Any]:
    """查询指定用户的五类条目收藏列表（GET /v0/users/{username}/collections）。"""
    name = _username(username)
    if name == "-":
        raise ValueError("username 不能为 '-'；查询当前登录本人的收藏请使用 get_my_collections")
    if subject_type is not None and (type(subject_type) is not int or subject_type not in (1, 2, 3, 4, 6)):
        raise ValueError("subject_type 必须是 1书籍、2动画、3音乐、4游戏、6三次元之一，或不传表示全部")
    if collection_type is not None and (type(collection_type) is not int or collection_type not in (1, 2, 3, 4, 5)):
        raise ValueError("collection_type 必须是 1想看、2看过、3在看、4搁置、5抛弃之一，或不传表示全部")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit 必须是 1 到 50 的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")

    params: dict[str, object] = {"limit": limit, "offset": offset}
    if subject_type is not None:
        params["subject_type"] = subject_type
    if collection_type is not None:
        params["type"] = collection_type
    path = f"/v0/users/{quote(name, safe='')}/collections?" + urlencode(params)
    result = _request_json(path, token=token) if token else _request_json(path)

    total = result.get("total")
    rows = result.get("data")
    if type(total) is not int or total < 0 or not isinstance(rows, list) or len(rows) > limit:
        raise BangumiApiError("用户收藏列表响应缺少有效 total/data，或超过请求上限")

    items: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise BangumiApiError("用户收藏列表包含无效记录")
        sid = row.get("subject_id")
        if type(sid) is not int or sid <= 0:
            raise BangumiApiError("用户收藏记录缺少有效 subject_id")
        row_stype = row.get("subject_type")
        row_ctype = row.get("type")
        if subject_type is not None and row_stype is not None and row_stype != subject_type:
            raise BangumiApiError("用户收藏记录条目类型与请求筛选不一致")
        if collection_type is not None and row_ctype is not None and row_ctype != collection_type:
            raise BangumiApiError("用户收藏记录收藏状态与请求筛选不一致")
        raw_subject = row.get("subject")
        subject: dict[str, Any] = raw_subject if isinstance(raw_subject, dict) else {}
        item: dict[str, Any] = {
            "subject_id": sid,
            "subject_type": row_stype if row_stype is not None else subject.get("type"),
            "type": row_ctype,
            "name": subject.get("name"),
            "name_cn": subject.get("name_cn"),
            "ep_status": row.get("ep_status"),
            "vol_status": row.get("vol_status"),
            "updated_at": row.get("updated_at"),
            "url": f"https://bgm.tv/subject/{sid}",
        }
        if include_comment:
            raw_tags = row.get("tags")
            item.update(
                comment=row.get("comment"),
                rate=row.get("rate"),
                tags=[t for t in raw_tags if isinstance(t, str)] if isinstance(raw_tags, list) else [],
                private=row.get("private"),
            )
        items.append(item)

    next_offset = offset + len(items)
    complete = next_offset >= total
    if not items and not complete:
        raise BangumiApiError("分页提前返回空页，不能当作已读取全部数据")
    return {
        "username": name,
        "total": total,
        "limit": limit,
        "offset": offset,
        "complete": complete,
        "next_offset": None if complete else next_offset,
        "data": items,
    }


def get_user_collection(
    username: str,
    subject_id: int,
    *,
    token: str | None = None,
) -> dict[str, Any]:
    """查询指定用户对单个条目的收藏状态与评价（GET /v0/users/{username}/collections/{subject_id}）。"""
    name = _username(username)
    if name == "-":
        raise ValueError("username 不能为 '-'；查询当前登录本人的单条收藏请使用 get_my_collection")
    _positive_id(subject_id, "subject_id")
    path = f"/v0/users/{quote(name, safe='')}/collections/{subject_id}"
    row = _request_json(path, token=token) if token else _request_json(path)
    if (
        type(row.get("subject_id")) is not int
        or row["subject_id"] != subject_id
        or type(row.get("type")) is not int
        or row["type"] not in (1, 2, 3, 4, 5)
    ):
        raise BangumiApiError("未获得目标条目的有效收藏记录")
    raw_subject = row.get("subject")
    subject: dict[str, Any] = raw_subject if isinstance(raw_subject, dict) else {}
    raw_tags = row.get("tags")
    return {
        "username": name,
        "subject_id": subject_id,
        "subject_type": row.get("subject_type") if row.get("subject_type") is not None else subject.get("type"),
        "type": row["type"],
        "name": subject.get("name"),
        "name_cn": subject.get("name_cn"),
        "ep_status": row.get("ep_status"),
        "vol_status": row.get("vol_status"),
        "rate": row.get("rate"),
        "comment": row.get("comment"),
        "tags": [t for t in raw_tags if isinstance(t, str)] if isinstance(raw_tags, list) else [],
        "private": row.get("private"),
        "updated_at": row.get("updated_at"),
        "url": f"https://bgm.tv/subject/{subject_id}",
    }


def get_user_character_collections(username: str, limit: int = 20, offset: int = 0) -> dict:
    """查询指定用户公开收藏的角色列表（GET /v0/users/{username}/collections/-/characters）。"""
    name = _username(username)
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit 必须是 1 到 50 的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    result = _request_json(f"/v0/users/{quote(name, safe='')}/collections/-/characters")
    data = result.get("data")
    if not isinstance(data, list):
        raise BangumiApiError("用户角色收藏响应缺少 data")
    rows = [{
        "character_id": row.get("id"),
        "name": row.get("name"),
        "type": row.get("type"),
        "created_at": row.get("created_at"),
        "url": f"https://bgm.tv/character/{row.get('id')}",
    } for row in data if isinstance(row, dict)]
    return _window(rows, limit, offset, 50)


def get_user_character_collection(username: str, character_id: int) -> dict:
    """查询指定用户对单个角色的公开收藏状态（GET /v0/users/{username}/collections/-/characters/{character_id}）。"""
    name = _username(username)
    _positive_id(character_id, "character_id")
    row = _request_json(f"/v0/users/{quote(name, safe='')}/collections/-/characters/{character_id}")
    return {
        "character_id": row.get("id", character_id),
        "name": row.get("name"),
        "type": row.get("type"),
        "created_at": row.get("created_at"),
        "url": f"https://bgm.tv/character/{row.get('id', character_id)}",
    }


def get_user_person_collections(username: str, limit: int = 20, offset: int = 0) -> dict:
    """查询指定用户公开收藏的人物列表（GET /v0/users/{username}/collections/-/persons）。"""
    name = _username(username)
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit 必须是 1 到 50 的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    result = _request_json(f"/v0/users/{quote(name, safe='')}/collections/-/persons")
    data = result.get("data")
    if not isinstance(data, list):
        raise BangumiApiError("用户人物收藏响应缺少 data")
    rows = [{
        "person_id": row.get("id"),
        "name": row.get("name"),
        "type": row.get("type"),
        "career": row.get("career") if isinstance(row.get("career"), list) else [],
        "created_at": row.get("created_at"),
        "url": f"https://bgm.tv/person/{row.get('id')}",
    } for row in data if isinstance(row, dict)]
    return _window(rows, limit, offset, 50)


def get_user_person_collection(username: str, person_id: int) -> dict:
    """查询指定用户对单个人物的公开收藏状态（GET /v0/users/{username}/collections/-/persons/{person_id}）。"""
    name = _username(username)
    _positive_id(person_id, "person_id")
    row = _request_json(f"/v0/users/{quote(name, safe='')}/collections/-/persons/{person_id}")
    return {
        "person_id": row.get("id", person_id),
        "name": row.get("name"),
        "type": row.get("type"),
        "career": row.get("career") if isinstance(row.get("career"), list) else [],
        "created_at": row.get("created_at"),
        "url": f"https://bgm.tv/person/{row.get('id', person_id)}",
    }


def get_index(index_id: int) -> dict:
    """按目录 ID 查询目录详情（GET /v0/indices/{index_id}）。"""
    _positive_id(index_id, "index_id")
    item = _request_json(f"/v0/indices/{index_id}")
    if item.get("id") != index_id:
        raise BangumiApiError("目录详情响应中的 ID 不符合预期")
    raw_creator = item.get("creator")
    creator: dict = raw_creator if isinstance(raw_creator, dict) else {}
    return {
        "index_id": index_id,
        "title": item.get("title"),
        "desc": item.get("desc"),
        "total": item.get("total"),
        "creator": {"username": creator.get("username"), "nickname": creator.get("nickname")} if creator else None,
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "url": f"https://bgm.tv/index/{index_id}",
    }


def get_index_subjects(
    index_id: int,
    subject_type: int | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """查询目录中包含的条目列表（GET /v0/indices/{index_id}/subjects）。"""
    _positive_id(index_id, "index_id")
    if subject_type is not None and (type(subject_type) is not int or subject_type not in (1, 2, 3, 4, 6)):
        raise ValueError("subject_type 必须是 1书籍、2动画、3音乐、4游戏、6三次元之一")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit 必须是 1 到 50 的整数")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    params: dict[str, object] = {"limit": limit, "offset": offset}
    if subject_type is not None:
        params["type"] = subject_type
    result = _request_json(f"/v0/indices/{index_id}/subjects?" + urlencode(params))
    data = result.get("data")
    total = result.get("total")
    if not isinstance(data, list) or type(total) is not int:
        raise BangumiApiError("目录条目响应缺少 data 或 total")
    rows = [{
        "subject_id": row.get("id"),
        "type": row.get("type"),
        "name": row.get("name"),
        "comment": row.get("comment"),
        "date": row.get("date"),
        "url": f"https://bgm.tv/subject/{row.get('id')}",
    } for row in data if isinstance(row, dict)]
    next_offset = offset + len(rows)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_offset": next_offset if next_offset < total else None,
        "data": rows,
    }

