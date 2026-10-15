"""Tiny nodal solver used ONLY by the test-suite on machines without ngspice (NGSPICE_OPTIONAL=1).
Supports R, V (DC), C (backward Euler, IC=). Anything else raises: this is not a simulator."""

from __future__ import annotations

import re

import numpy as np

from .base import SimulationEngine, SimulationError, SimulationResult
from ..model.units import parse_spice_value


class TestFallbackEngine(SimulationEngine):
    __test__ = False  # not a pytest class
    name = "test-fallback"

    def is_available(self) -> bool:
        return True

    @staticmethod
    def _parse(deck: str):
        rs, vs, cs = [], [], []
        for ln in deck.splitlines():
            t = ln.split()
            if not t or t[0].startswith(("*", ".")):
                continue
            c = t[0][0].upper()
            if c == "R":
                rs.append((t[1], t[2], parse_spice_value(t[3])))
            elif c == "V":
                vs.append((t[0], t[1], t[2], parse_spice_value(t[-1])))
            elif c == "C":
                m = re.search(r"ic=(\S+)", ln, re.I)
                cs.append((t[0], t[1], t[2], parse_spice_value(t[3]), float(m.group(1)) if m else 0.0))
            else:
                raise SimulationError(f"fallback solver does not support element {t[0]}")
        return rs, vs, cs

    def _solve(self, deck: str, steps: int, dt: float | None, uic: bool) -> SimulationResult:
        rs, vs, cs = self._parse(deck)
        nodes = sorted({n for e in rs for n in e[:2]} | {n for e in vs for n in e[1:3]}
                       | {n for e in cs for n in e[1:3]} - {"0"})
        idx = {n: i for i, n in enumerate(nodes)}
        n, m = len(nodes), len(vs)
        vc = {c[0]: c[4] for c in cs}
        res = SimulationResult(node_voltages={k: [] for k in nodes})
        for step in range(steps + 1):
            if step == 0 and dt is not None and uic:
                x = None
            else:
                a = np.zeros((n + m, n + m))
                b = np.zeros(n + m)

                def stamp(p, q, g):
                    for u, w, s in ((p, p, 1), (q, q, 1), (p, q, -1), (q, p, -1)):
                        if u in idx and w in idx:
                            a[idx[u], idx[w]] += s * g
                for p, q, r in rs:
                    stamp(p, q, 1.0 / r)
                if dt is not None:
                    for name, p, q, cap, _ in cs:
                        g = cap / dt
                        stamp(p, q, g)
                        if p in idx:
                            b[idx[p]] += g * vc[name]
                        if q in idx:
                            b[idx[q]] -= g * vc[name]
                else:
                    for _, p, q, _, _ in cs:
                        stamp(p, q, 1e-12)
                for k, (_, p, q, val) in enumerate(vs):
                    if p in idx:
                        a[idx[p], n + k] += 1; a[n + k, idx[p]] += 1
                    if q in idx:
                        a[idx[q], n + k] -= 1; a[n + k, idx[q]] -= 1
                    b[n + k] = val
                x = np.linalg.solve(a, b)
            for node in nodes:
                res.node_voltages[node].append(0.0 if x is None else float(x[idx[node]]))
            if x is not None and dt is not None:
                for name, p, q, _, _ in cs:
                    vc[name] = (x[idx[p]] if p in idx else 0.0) - (x[idx[q]] if q in idx else 0.0)
            res.time_s.append(0.0 if dt is None else step * dt)
        return res

    def run_dc_op(self, spice_deck: str) -> SimulationResult:
        return self._solve(spice_deck, 0, None, False)

    def run_transient(self, spice_deck: str, t_step: float, t_stop: float,
                      uic: bool | None = None) -> SimulationResult:
        return self._solve(spice_deck, max(1, round(t_stop / t_step)), t_step, True)
