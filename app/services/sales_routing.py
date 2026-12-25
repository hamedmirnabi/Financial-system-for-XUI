from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.bot.state import ensure_bot_plans_group, parse_inbound_ids_csv
from app.models import (
    SERVICE_MODE_ICONS,
    SERVICE_MODE_LABELS,
    SERVICE_MODES,
    BotOrder,
    BotSalesLocation,
    ClientSnapshot,
    GroupRule,
    Plan,
    XuiNode,
)
from app.routers.nodes_router import build_client_for_node, ensure_default_node, select_least_loaded_node
from app.services.notification_service import get_notification_config
from app.services.sync_engine import normalize_email

COUNTRY_FLAG_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("آمریکا", "امریکا", "usa", "us", "united states", "america"), "🇺🇸"),
    (("هلند", "netherlands", "nl", "holland"), "🇳🇱"),
    (("آلمان", "المان", "germany", "de"), "🇩🇪"),
    (("فرانسه", "france", "fr"), "🇫🇷"),
    (("انگلیس", "بریتانیا", "انگلستان", "uk", "gb", "britain", "england"), "🇬🇧"),
    (("ترکیه", "turkey", "tr"), "🇹🇷"),
    (("فنلاند", "finland", "fi"), "🇫🇮"),
    (("امارات", "دبی", "uae", "ae", "dubai"), "🇦🇪"),
    (("کانادا", "canada", "ca"), "🇨🇦"),
    (("سنگاپور", "singapore", "sg"), "🇸🇬"),
    (("سوئیس", "سوییس", "switzerland", "ch"), "🇨🇭"),
    (("سوئد", "sweden", "se"), "🇸🇪"),
    (("ایتالیا", "italy", "it"), "🇮🇹"),
    (("اسپانیا", "spain", "es"), "🇪🇸"),
    (("اتریش", "austria", "at"), "🇦🇹"),
    (("لهستان", "poland", "pl"), "🇵🇱"),
    (("ژاپن", "japan", "jp"), "🇯🇵"),
    (("استرالیا", "australia", "au"), "🇦🇺"),
    (("روسیه", "russia", "ru"), "🇷🇺"),
    (("ایران", "iran", "ir"), "🇮🇷"),
]


def detect_flag_for_country(name: str, explicit_flag: str = "") -> str:
    raw_flag = (explicit_flag or "").strip()
    if raw_flag:
        return raw_flag
    txt = (name or "").strip()
    # Check if name already starts with a regional indicator / emoji
    if txt and ord(txt[0]) >= 0x1F1E6:
        return txt.split()[0][:4]
    low = txt.lower()
    for keywords, flag in COUNTRY_FLAG_HINTS:
        if any(k in low for k in keywords):
            return flag
    return "🌐"


def slugify_location_code(name: str, existing_codes: set[str] | None = None) -> str:
    low = (name or "").strip().lower()
    known = {
        "آمریکا": "us", "امریکا": "us", "usa": "us", "america": "us",
        "هلند": "nl", "netherlands": "nl", "holland": "nl",
        "آلمان": "de", "المان": "de", "germany": "de",
        "فرانسه": "fr", "france": "fr",
        "انگلیس": "uk", "بریتانیا": "uk", "england": "uk",
        "ترکیه": "tr", "turkey": "tr",
        "فنلاند": "fi", "finland": "fi",
        "امارات": "ae", "دبی": "ae", "uae": "ae",
        "کانادا": "ca", "canada": "ca",
        "سنگاپور": "sg", "singapore": "sg",
        "سوئیس": "ch", "سوییس": "ch", "switzerland": "ch",
        "سوئد": "se", "sweden": "se",
        "ایتالیا": "it", "italy": "it",
        "اسپانیا": "es", "spain": "es",
        "اتریش": "at", "austria": "at",
        "لهستان": "pl", "poland": "pl",
        "ژاپن": "jp", "japan": "jp",
    }
    base = ""
    for k, v in known.items():
        if k in low:
            base = v
            break
    if not base:
        ascii_only = re.sub(r"[^a-z0-9]+", "_", low).strip("_")
        base = ascii_only[:16] or "loc"
    existing = existing_codes or set()
    code = base
    idx = 2
    while code in existing:
        code = f"{base}_{idx}"
        idx += 1
    return code


def parse_json_int_list(raw: str | list[int] | None) -> list[int]:
    if isinstance(raw, list):
        return sorted({int(x) for x in raw if str(x).strip().isdigit()})
    if not raw:
        return []
    txt = str(raw).strip()
    if txt.startswith("["):
        try:
            arr = json.loads(txt)
            if isinstance(arr, list):
                return sorted({int(x) for x in arr if str(x).strip().isdigit()})
        except Exception:
            pass
    return parse_inbound_ids_csv(txt)


def mode_display_label(mode: str, with_icon: bool = True) -> str:
    m = (mode or "").strip().lower()
    lbl = SERVICE_MODE_LABELS.get(m, m or "عمومی")
    if with_icon:
        icon = SERVICE_MODE_ICONS.get(m, "🎯")
        return f"{icon} {lbl}"
    return lbl


def location_display_name(loc: BotSalesLocation | None) -> str:
    if not loc:
        return ""
    flag = (loc.flag or "").strip()
    name = (loc.name or "").strip()
    if flag and name.startswith(flag):
        return name
    return f"{flag} {name}".strip()


def ensure_bot_mode_groups(db: Session) -> dict[str, GroupRule]:
    """Ensure the 3 dedicated storefront plan groups exist:
    - 'social' -> GroupRule 'Social'
    - 'ai'     -> GroupRule 'AI'
    - 'both'   -> GroupRule 'BotSales' (the main bot_sales_group)
    """
    both_grp = ensure_bot_plans_group(db)
    groups: dict[str, GroupRule] = {"both": both_grp}

    for mode_key, grp_name, prefix, notes in [
        ("social", "Social", "social_", "گروه اختصاصی پلن‌های شبکه‌های اجتماعی (ربات و مینی‌اپ)"),
        ("ai", "AI", "ai_", "گروه اختصاصی پلن‌های هوش مصنوعی (ربات و مینی‌اپ)"),
    ]:
        grp = (
            db.query(GroupRule)
            .filter(GroupRule.name.ilike(grp_name))
            .first()
        )
        if grp is None:
            grp = GroupRule(
                name=grp_name,
                match_type="prefix",
                pattern=prefix,
                priority=45,
                is_free=False,
                notes=notes,
            )
            db.add(grp)
            db.commit()
            db.refresh(grp)
        groups[mode_key] = grp

    return groups


def get_group_for_mode(db: Session, service_mode: str) -> GroupRule:
    groups = ensure_bot_mode_groups(db)
    m = (service_mode or "both").strip().lower()
    return groups.get(m, groups["both"])


def get_all_bot_group_ids(db: Session) -> dict[str, int]:
    groups = ensure_bot_mode_groups(db)
    return {k: g.id for k, g in groups.items()}


def get_mode_for_group_id(db: Session, group_id: int | None) -> str:
    if not group_id:
        return "both"
    gmap = get_all_bot_group_ids(db)
    for m, gid in gmap.items():
        if gid == group_id:
            return m
    return "both"


def get_plans_for_location_and_mode(
    db: Session,
    location_id: int | None,
    service_mode: str,
    *,
    active_only: bool = True,
) -> list[Plan]:
    """Return plans for the selected (location, mode).

    Plans belong to the mode's dedicated group (Social, AI, or BotSales for 'both').
    A plan with location_id=None applies to all countries; a plan with a specific
    location_id applies only to that country.
    """
    grp = get_group_for_mode(db, service_mode)
    q = db.query(Plan).filter(Plan.group_id == grp.id)
    if active_only:
        q = q.filter(Plan.is_active.is_(True))
    if location_id:
        q = q.filter(or_(Plan.location_id.is_(None), Plan.location_id == int(location_id)))
    return q.order_by(Plan.price.asc(), Plan.id.asc()).all()


def get_location_mode_inbounds(loc: BotSalesLocation, service_mode: str) -> list[int]:
    m = (service_mode or "both").strip().lower()
    if m == "social":
        return parse_json_int_list(loc.social_inbound_ids)
    if m == "ai":
        return parse_json_int_list(loc.ai_inbound_ids)
    both = parse_json_int_list(loc.both_inbound_ids)
    if both:
        return both
    # Auto-union fallback when sample_both_email is not set separately
    return sorted(set(parse_json_int_list(loc.social_inbound_ids)) | set(parse_json_int_list(loc.ai_inbound_ids)))


def get_location_mode_sample_email(loc: BotSalesLocation, service_mode: str) -> str:
    m = (service_mode or "both").strip().lower()
    if m == "social":
        return (loc.sample_social_email or "").strip()
    if m == "ai":
        return (loc.sample_ai_email or "").strip()
    return (loc.sample_both_email or "").strip()


async def inspect_sample_client(
    db: Session,
    sample_email: str,
    preferred_node_id: int = 0,
) -> dict[str, Any]:
    """Inspect a 3x-ui sample client by email and extract its node_id and inbound_ids.

    Queries live 3x-ui first for 100% up-to-date inbound allocation, with automatic
    fallback to local ClientSnapshot rows if the panel is unreachable.
    """
    clean = (sample_email or "").strip()
    if not clean or clean in ("-", "ندارد", "none", "null"):
        return {"found": False, "email": "", "node_id": 0, "inbound_ids": [], "inbounds": [], "source": "empty"}

    norm = normalize_email(clean)
    ensure_default_node(db)

    nodes_query = db.query(XuiNode).filter(XuiNode.is_active.is_(True)).order_by(XuiNode.is_default.desc(), XuiNode.id.asc())
    nodes = nodes_query.all()
    if preferred_node_id > 0:
        nodes.sort(key=lambda n: (0 if n.id == preferred_node_id else 1, n.id))

    # 1. Try live 3x-ui panels first
    for node in nodes:
        try:
            _n, xui = build_client_for_node(db, node.id)
            remote_clients = await xui.list_clients()
            matches = [c for c in remote_clients if normalize_email(c.email) == norm]
            if matches:
                seen: dict[int, str] = {}
                for c in matches:
                    seen[int(c.inbound_id)] = c.inbound_remark or f"Inbound-{c.inbound_id}"
                inb_ids = sorted(seen.keys())
                return {
                    "found": True,
                    "email": matches[0].email,
                    "node_id": node.id,
                    "node_name": node.name,
                    "inbound_ids": inb_ids,
                    "inbounds": [{"id": i, "remark": seen[i]} for i in inb_ids],
                    "source": "live_3xui",
                }
        except Exception:
            continue

    # 2. Fallback to local ClientSnapshot table
    snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
    if snaps:
        node_id = int(snaps[0].node_id or 1)
        node_obj = db.query(XuiNode).filter(XuiNode.id == node_id).first()
        seen_snap: dict[int, str] = {}
        for s in snaps:
            seen_snap[int(s.inbound_id)] = s.inbound_remark or f"Inbound-{s.inbound_id}"
        inb_ids = sorted(seen_snap.keys())
        return {
            "found": True,
            "email": snaps[0].email,
            "node_id": node_id,
            "node_name": node_obj.name if node_obj else f"Node #{node_id}",
            "inbound_ids": inb_ids,
            "inbounds": [{"id": i, "remark": seen_snap[i]} for i in inb_ids],
            "source": "snapshot",
        }

    return {
        "found": False,
        "email": clean,
        "node_id": 0,
        "inbound_ids": [],
        "inbounds": [],
        "source": "not_found",
    }


async def sync_location_samples(db: Session, loc: BotSalesLocation) -> dict[str, Any]:
    """Re-inspect all configured sample users for a BotSalesLocation and persist resolved inbounds."""
    meta: dict[str, Any] = {}
    detected_node_id = int(loc.node_id or 0)
    results: dict[str, Any] = {}

    for mode_key, email_attr, ids_attr in [
        ("social", "sample_social_email", "social_inbound_ids"),
        ("ai", "sample_ai_email", "ai_inbound_ids"),
        ("both", "sample_both_email", "both_inbound_ids"),
    ]:
        sample_email = (getattr(loc, email_attr) or "").strip()
        if not sample_email:
            results[mode_key] = {"configured": False, "found": False, "inbound_ids": [], "inbounds": []}
            continue
        info = await inspect_sample_client(db, sample_email, preferred_node_id=detected_node_id)
        results[mode_key] = {"configured": True, **info}
        if info["found"]:
            setattr(loc, ids_attr, json.dumps(info["inbound_ids"]))
            meta[mode_key] = {
                "email": info["email"],
                "node_id": info["node_id"],
                "node_name": info.get("node_name", ""),
                "inbounds": info["inbounds"],
                "source": info["source"],
            }
            if detected_node_id <= 0 and info["node_id"] > 0:
                detected_node_id = int(info["node_id"])

    # If no explicit sample_both_email, compute union of social + ai
    if not (loc.sample_both_email or "").strip():
        soc_ids = parse_json_int_list(loc.social_inbound_ids)
        ai_ids = parse_json_int_list(loc.ai_inbound_ids)
        union_ids = sorted(set(soc_ids) | set(ai_ids))
        if union_ids:
            loc.both_inbound_ids = json.dumps(union_ids)
            combined_inbs: dict[int, str] = {}
            for mk in ("social", "ai"):
                for item in (meta.get(mk) or {}).get("inbounds") or []:
                    combined_inbs[int(item["id"])] = str(item.get("remark") or f"Inbound-{item['id']}")
            meta["both"] = {
                "email": "(ترکیب خودکار Social + AI)",
                "node_id": detected_node_id,
                "inbounds": [{"id": i, "remark": combined_inbs.get(i, f"Inbound-{i}")} for i in union_ids],
                "source": "auto_union",
            }

    if detected_node_id > 0:
        loc.node_id = detected_node_id
    loc.resolved_meta_json = json.dumps(meta, ensure_ascii=False)
    loc.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(loc)
    return results


def serialize_location(loc: BotSalesLocation) -> dict[str, Any]:
    try:
        meta = json.loads(loc.resolved_meta_json or "{}")
        if not isinstance(meta, dict):
            meta = {}
    except Exception:
        meta = {}
    return {
        "id": loc.id,
        "code": loc.code,
        "name": loc.name,
        "flag": loc.flag,
        "display_name": location_display_name(loc),
        "sort_order": loc.sort_order,
        "is_active": bool(loc.is_active),
        "node_id": int(loc.node_id or 0),
        "sample_social_email": loc.sample_social_email,
        "sample_ai_email": loc.sample_ai_email,
        "sample_both_email": loc.sample_both_email,
        "social_inbound_ids": parse_json_int_list(loc.social_inbound_ids),
        "ai_inbound_ids": parse_json_int_list(loc.ai_inbound_ids),
        "both_inbound_ids": get_location_mode_inbounds(loc, "both"),
        "resolved_meta": meta,
    }


async def resolve_order_provisioning_target(
    db: Session,
    order: BotOrder,
    cfg: dict[str, Any],
):
    """Resolve (node_obj, xui_client, inbound_ids, group_name) for a new BotOrder.

    Priority:
    1. Order's selected BotSalesLocation + service_mode (re-verifies live sample user if available,
       falling back to cached inbound_ids on the location/order).
    2. Fallback to global bot_default_node_id / bot_default_inbound_ids.
    """
    service_mode = (order.service_mode or "").strip().lower()
    mode_grp = get_group_for_mode(db, service_mode or "both") if service_mode else ensure_bot_plans_group(db)
    target_group_name = mode_grp.name

    node_id = int(order.target_node_id or 0)
    inbound_ids = parse_json_int_list(order.resolved_inbound_ids)

    loc = (
        db.query(BotSalesLocation).filter(BotSalesLocation.id == order.location_id).first()
        if order.location_id
        else None
    )
    if loc:
        if node_id <= 0 and loc.node_id > 0:
            node_id = int(loc.node_id)
        # Try live refresh from sample client so any inbound changes on the template apply automatically
        sample_email = get_location_mode_sample_email(loc, service_mode or "both")
        if sample_email:
            live = await inspect_sample_client(db, sample_email, preferred_node_id=node_id)
            if live.get("found") and live.get("inbound_ids"):
                inbound_ids = live["inbound_ids"]
                if live.get("node_id", 0) > 0:
                    node_id = int(live["node_id"])
        if not inbound_ids:
            inbound_ids = get_location_mode_inbounds(loc, service_mode or "both")

    if node_id <= 0:
        node_id = int(cfg.get("bot_default_node_id") or 0)
    if node_id <= 0:
        node_id = select_least_loaded_node(db).id

    node_obj, xui = build_client_for_node(db, node_id)

    if not inbound_ids:
        inbound_ids = parse_inbound_ids_csv(cfg.get("bot_default_inbound_ids", ""))
    if not inbound_ids:
        try:
            inbounds = await xui.list_inbounds()
            inbound_ids = [int(i["id"]) for i in inbounds if i.get("enable", True)]
            if not inbound_ids and inbounds:
                inbound_ids = [int(inbounds[0]["id"])]
        except Exception:
            inbound_ids = [1]
    if not inbound_ids:
        inbound_ids = [1]

    return node_obj, xui, inbound_ids, target_group_name
