"""Groups of sheet objects: {"id": "G1", "members": [...]}, where a member is an object or another group.

A group is selected, moved, turned, copied and deleted as a whole. Ungrouping takes off the outermost level only.
"""

from __future__ import annotations


def clean(data) -> list[dict]:
    """The groups of a saved sheet, checked: a member belongs to one group, and no group is inside itself."""
    groups = [{"id": str(g["id"]), "members": [str(m) for m in g["members"]]} for g in data]
    ids = [g["id"] for g in groups]
    members = [m for g in groups for m in g["members"]]
    if len(set(ids)) != len(ids) or len(set(members)) != len(members):
        raise ValueError("the groups of the project are damaged")
    parents = _parents(groups)
    for gid in ids:
        seen = set()
        while gid in parents:
            if gid in seen:
                raise ValueError("the groups of the project are damaged")
            seen.add(gid)
            gid = parents[gid]
    return groups


def _parents(groups) -> dict[str, str]:
    return {member: g["id"] for g in groups for member in g["members"]}


def live(groups: list[dict], present) -> list[dict]:
    """Without the members that are gone; a group of one is no group."""
    out = list(groups)
    while True:
        ids = {g["id"] for g in out}
        dissolved = {}
        kept = []
        for g in out:
            members = [m for m in g["members"] if m in ids or m in present]
            if len(members) < 2:
                dissolved[g["id"]] = members
            else:
                kept.append(g if members == g["members"] else {"id": g["id"], "members": members})
        if dissolved:
            kept = [{"id": g["id"], "members": [x for m in g["members"] for x in (dissolved[m] if m in dissolved else [m])]}
                    for g in kept]
        if kept == out:
            return out
        out = kept


def leaves(groups: list[dict], gid: str) -> list[str]:
    """All objects of a group, also those of the groups inside it."""
    table = {g["id"]: g["members"] for g in groups}
    todo, out = [gid], []
    while todo:
        item = todo.pop(0)
        if item in table:
            todo += table[item]
        else:
            out.append(item)
    return out


def outermost(groups: list[dict]) -> dict[str, str]:
    """For each grouped object the id of the outermost group that holds it."""
    parents = _parents(groups)
    return {leaf: g["id"] for g in groups if g["id"] not in parents for leaf in leaves(groups, g["id"])}


def expand(groups: list[dict], ids) -> list[str]:
    """The objects `ids` and everything that is grouped with them."""
    top = outermost(groups)
    out = dict.fromkeys(ids)
    for gid in dict.fromkeys(top[i] for i in ids if i in top):
        out.update(dict.fromkeys(leaves(groups, gid)))
    return list(out)


def new_id(groups: list[dict], taken=()) -> str:
    n = 1
    used = {g["id"] for g in groups} | set(taken)
    while f"G{n}" in used:
        n += 1
    return f"G{n}"


def joined(groups: list[dict], ids) -> list[dict]:
    """The groups with a new one around `ids`. ValueError if there is nothing to join."""
    top = outermost(groups)
    parts = list(dict.fromkeys(top.get(i, i) for i in ids))
    if len(parts) < 2:
        raise ValueError("these objects are one group already" if parts and parts[0] in top.values()
                         else "select two or more objects to group them")
    return [*groups, {"id": new_id(groups), "members": parts}]


def parted(groups: list[dict], ids) -> list[dict]:
    """The groups without the outermost ones that hold any of `ids`."""
    top = outermost(groups)
    gone = {top[i] for i in ids if i in top}
    if not gone:
        raise ValueError("select a group to ungroup it")
    return [g for g in groups if g["id"] not in gone]


__all__ = ["clean", "expand", "joined", "leaves", "live", "new_id", "outermost", "parted"]
