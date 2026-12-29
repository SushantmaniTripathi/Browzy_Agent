"""Playwright driver used by ``resilient_agent.ResilientAgent``.

Differences from the old observation layer that matter for accuracy:

* Every interactive element gets a ``data-bz-id`` number on each observation,
  so a click targets exactly one element (the old text-match clicked the first
  of several lookalikes).
* Up to 120 elements are collected and the *agent* ranks them against the goal
  (the old code kept the first 25 in DOM order, which dropped the "Buy now"
  button on busy pages).
* Page changes are detected by polling a cheap fingerprint instead of fixed
  sleeps, which keeps latency low and avoids acting on a half-loaded page.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any, Awaitable, Callable, Dict, Optional

OBSERVE_JS = r"""
() => {
  document.querySelectorAll('[data-bz-id]').forEach(e => e.removeAttribute('data-bz-id'));
  const sel = 'a[href], button, input:not([type=hidden]), textarea, select, ' +
    '[role=button], [role=link], [role=menuitem], [role=tab], [role=option], ' +
    '[role=listitem][tabindex], [role=searchbox], [role=combobox], ' +
    '[contenteditable="true"], [onclick]';
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const st = getComputedStyle(el);
    return !(st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0');
  };
  const items = [];
  const seen = new Set();
  let id = 0;
  for (const el of document.querySelectorAll(sel)) {
    if (items.length >= 120) break;
    if (!visible(el)) continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const img = el.querySelector('img[alt]');
    const name = norm(
      el.getAttribute('aria-label') || el.getAttribute('placeholder') ||
      (['submit', 'button'].includes(type) ? el.value : '') ||
      el.innerText || el.textContent || el.getAttribute('title') ||
      (img ? img.getAttribute('alt') : '') || el.getAttribute('name') || el.id
    ).slice(0, 90);
    if (!name) continue;
    const role = el.getAttribute('role') ||
      (tag === 'a' ? 'link' : tag === 'button' ? 'button' :
       (tag === 'input' || tag === 'textarea' || tag === 'select') ? 'input' : tag);
    const href = tag === 'a' ? (el.getAttribute('href') || '').slice(0, 80) : '';
    const key = role + '|' + name + '|' + href;
    if (seen.has(key)) continue;
    seen.add(key);
    const r = el.getBoundingClientRect();
    el.setAttribute('data-bz-id', String(id));
    items.push({
      id: id++, role, name, tag, type, href,
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      in_view: r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth,
      y: Math.round(r.top + scrollY),
    });
  }
  const dlg = document.querySelector('[role=dialog], [aria-modal=true], dialog[open]');
  const frames = Array.from(document.querySelectorAll('iframe')).some(f => {
    const s = ((f.getAttribute('src') || '') + ' ' + (f.getAttribute('title') || '')).toLowerCase();
    return /captcha|recaptcha|hcaptcha|turnstile|challenge/.test(s) && visible(f);
  });
  const pw = Array.from(document.querySelectorAll('input[type=password]')).some(visible);
  return {
    url: location.href,
    title: document.title,
    text: norm(document.body ? document.body.innerText : '').slice(0, 2500),
    dialog: dlg && visible(dlg) ? norm(dlg.innerText).slice(0, 400) : '',
    elements: items,
    has_password: pw,
    captcha_frame: frames,
  };
}
"""

_FP_JS = r"""
() => {
  const els = document.querySelectorAll(
    'a[href], button, input:not([type=hidden]), textarea, select, ' +
    '[role=button], [role=link], [role=menuitem], [role=tab], [role=option], ' +
    '[role=searchbox], [role=combobox], [contenteditable="true"], [onclick]'
  );
  const labels = [];
  for (const el of Array.from(els).slice(0, 60)) {
    const text = (el.innerText || el.value || el.getAttribute('aria-label') || '')
      .replace(/\s+/g, ' ').trim().slice(0, 40);
    labels.push((el.getAttribute('role') || el.tagName) + ':' + text);
  }
  return location.href + '|' + document.title + '|' +
    (document.body ? document.body.innerText.length : 0) + '|' +
    els.length + '|' + labels.join('|') + '|' +
    (document.body ? document.body.innerText.slice(0, 300) : '');
}
"""


class PlaywrightDriver:
    """Thin async adapter over the shared Playwright page."""

    def __init__(
        self,
        get_page: Callable[[], Awaitable[Any]],
        new_tab: Callable[[], Awaitable[Any]],
        search_fn: Callable[[Any, str], Awaitable[Dict[str, Any]]],
        dismiss_fn: Callable[[Any], Awaitable[None]],
    ) -> None:
        self._get_page = get_page
        self._new_tab = new_tab
        self._search_fn = search_fn
        self._dismiss_fn = dismiss_fn

    async def observe(self) -> Dict[str, Any]:
        page = await self._get_page()
        if page is None:
            return {"ok": False, "error": "no page"}
        try:
            data = await page.evaluate(OBSERVE_JS)
        except Exception as exc:  # navigation in flight, page closed, ...
            return {"ok": False, "error": str(exc)[:200]}
        if not isinstance(data, dict):
            return {"ok": False, "error": "Page observation returned an unexpected result."}
        raw_elements = data.get("elements")
        elements = raw_elements if isinstance(raw_elements, list) else []
        elements = [item for item in elements if isinstance(item, dict)]
        data["elements"] = elements
        sig = "|".join(
            [str(data.get("url")), str(data.get("title"))]
            + [
                f"{item.get('role', '')}:{item.get('name', '')}"
                for item in elements[:60]
            ]
            + [str(data.get("text") or "")[:300]]
        )
        data["fp"] = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]
        data["ok"] = True
        return data

    async def fingerprint(self) -> str:
        page = await self._get_page()
        if page is None:
            return ""
        try:
            raw = await page.evaluate(_FP_JS)
        except Exception:
            return ""
        return hashlib.sha1(str(raw).encode("utf-8")).hexdigest()[:16]

    async def settle(self, before: str, timeout: float = 1.25) -> bool:
        """Wait until the page visibly changes (or the bound expires)."""
        page = await self._get_page()
        waited = 0.0
        while waited < timeout:
            await asyncio.sleep(0.15)
            waited += 0.15
            if await self.fingerprint() != before:
                try:
                    if page is not None:
                        await page.wait_for_load_state("domcontentloaded", timeout=2500)
                except Exception:
                    pass
                await asyncio.sleep(0.15)
                return True
        return False

    async def goto(self, url: str) -> None:
        page = await self._get_page()
        if page is None:
            raise RuntimeError("The browser window is not open.")
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await self._dismiss_fn(page)

    @staticmethod
    def _element_id(el_id: Any) -> Optional[int]:
        if isinstance(el_id, bool):
            return None
        if isinstance(el_id, float) and not el_id.is_integer():
            return None
        try:
            value = int(el_id)
        except (TypeError, ValueError, OverflowError):
            return None
        return value if value >= 0 else None

    async def click(self, el_id: int) -> Dict[str, Any]:
        page = await self._get_page()
        if page is None:
            return {"ok": False, "error": "no page"}
        target_id = self._element_id(el_id)
        if target_id is None:
            return {"ok": False, "error": "invalid element id"}
        locator = page.locator(f'[data-bz-id="{target_id}"]').first
        try:
            await locator.scroll_into_view_if_needed(timeout=2000)
            await locator.click(timeout=4000)
            return {"ok": True}
        except Exception as exc:
            first_error = str(exc)[:120]
        try:  # overlays can intercept real clicks; a DOM click still works
            clicked = await page.evaluate(
                "(i) => { const e = document.querySelector(`[data-bz-id=\"${i}\"]`);"
                " if (!e || e.disabled || e.getAttribute('aria-disabled') === 'true')"
                " return false;"
                " const st = getComputedStyle(e); const r = e.getBoundingClientRect();"
                " if (r.width < 2 || r.height < 2 || st.visibility === 'hidden'"
                " || st.display === 'none' || st.opacity === '0') return false;"
                " e.click(); return true; }",
                target_id,
            )
            if clicked:
                return {"ok": True}
        except Exception:
            pass
        return {"ok": False, "error": first_error}

    async def type_text(self, el_id: int, text: str, submit: bool) -> Dict[str, Any]:
        page = await self._get_page()
        if page is None:
            return {"ok": False, "error": "no page"}
        target_id = self._element_id(el_id)
        if target_id is None:
            return {"ok": False, "error": "invalid element id"}
        locator = page.locator(f'[data-bz-id="{target_id}"]').first
        try:
            await locator.scroll_into_view_if_needed(timeout=2000)
            await locator.click(timeout=3000)
            await locator.fill("", timeout=3000)
            await page.keyboard.type(text, delay=10)
            if submit:
                await page.keyboard.press("Enter")
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:120]}

    async def search(self, query: str) -> Dict[str, Any]:
        page = await self._get_page()
        if page is None:
            return {"ok": False, "reason": "no page"}
        return await self._search_fn(page, query)

    async def back(self) -> None:
        page = await self._get_page()
        if page is not None:
            try:
                await page.go_back(timeout=8000)
            except Exception:
                pass

    async def scroll(self, direction: str) -> None:
        page = await self._get_page()
        if page is not None:
            amount = -700 if direction == "up" else 700
            await page.mouse.wheel(0, amount)

    async def new_tab(self) -> None:
        await self._new_tab()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
