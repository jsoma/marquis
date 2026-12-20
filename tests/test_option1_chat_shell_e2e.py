"""Chromium E2E for Option 1 Chat Shell: centered chat, sidebar, tab strip, embedded previews,
auto-progressing docked -> hover pill -> hover popover layout, and reopen-existing persistence."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import laceleaf

from browser_helpers import _run_pw
from marquis.server import ShellRuntime, ShellServer

_CAPITALS = [
    ("Iceland", "Reykjavik", 64.1466, -21.9426),
    ("Norway", "Oslo", 59.9139, 10.7522),
    ("Sweden", "Stockholm", 59.3293, 18.0686),
    ("Finland", "Helsinki", 60.1699, 24.9384),
    ("Denmark", "Copenhagen", 55.6761, 12.5683),
    ("Ireland", "Dublin", 53.3498, -6.2603),
    ("Netherlands", "Amsterdam", 52.3676, 4.9041),
    ("Germany", "Berlin", 52.5200, 13.4050),
    ("France", "Paris", 48.8566, 2.3522),
    ("Austria", "Vienna", 48.2082, 16.3738),
    ("Italy", "Rome", 41.9028, 12.4964),
    ("Portugal", "Lisbon", 38.7223, -9.1393),
]

_E2E_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const BLANK_PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox", "--use-gl=angle", "--use-angle=swiftshader"],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  const watch = (page) => {
    page.on("pageerror", (e) => errors.push(e?.message || String(e)));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  };
  const openPage = async () => {
    const page = await ctx.newPage();
    await page.route("https://tile.openstreetmap.org/**", (route) => route.fulfill({ status: 200, contentType: "image/png", body: BLANK_PNG }));
    watch(page);
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
    return page;
  };
  const ws = (page) => page.evaluate(() => window.marquis.workspace());

  const page = await openPage();
  const out = {};

  // 1. Fresh load: Centered Chat, 0 panes, visible connected tab strip ([Chat], no + button), toggleable sidebar
  out.initial = await page.evaluate(() => {
    const chatTab = document.querySelector('.shell-tab[data-tab="chat"]');
    const cs = chatTab ? getComputedStyle(chatTab) : null;
    return {
      ws: window.marquis.workspace(),
      chatModeAttr: document.querySelector("#shell-app")?.dataset.chatMode,
      tabbarVisible: Boolean(document.querySelector("#shell-tabbar")?.offsetParent),
      chatTabCurrent: chatTab?.getAttribute("aria-current"),
      chatTabConnected: Boolean(cs && cs.borderBottomLeftRadius === "0px" && cs.borderBottomRightRadius === "0px" && cs.boxShadow === "none"),
      addTabPresent: Boolean(document.querySelector(".shell-tab-add")),
      sidebarVisible: Boolean(document.querySelector("#shell-sidebar")?.offsetParent),
    };
  });

  await page.click("#sidebar-toggle");
  await page.waitForSelector("#shell-sidebar .sidebar-section", { timeout: 10000 });
  out.sidebarOpened = await page.evaluate(() => {
    const sysDetails = document.querySelector("#shell-sidebar .sidebar-system-tables");
    return {
      sidebarOpen: window.marquis.workspace().sidebarOpen,
      visible: Boolean(document.querySelector("#shell-sidebar")?.offsetParent),
      sections: [...document.querySelectorAll("#shell-sidebar .sidebar-section")].map((s) => s.dataset.section),
      userTables: [...document.querySelectorAll("#shell-sidebar .sidebar-user-tables .sidebar-table-item")].map((li) => li.dataset.table),
      tableText: document.querySelector('#shell-sidebar .sidebar-table-item[data-table="capital_geocodes"]')?.innerText || "",
      shapes: [...document.querySelectorAll('#shell-sidebar .sidebar-table-item[data-table="capital_geocodes"] .sidebar-shape-btn')]
        .map((b) => b.textContent.trim()),
      notesShapes: [...document.querySelectorAll('#shell-sidebar .sidebar-table-item[data-table="notes"] .sidebar-shape-btn')]
        .map((b) => b.textContent.trim()),
      systemCollapsed: Boolean(sysDetails && !sysDetails.open),
      systemSummary: sysDetails?.querySelector("summary")?.textContent.trim() || "",
      systemTables: [...document.querySelectorAll("#shell-sidebar .sidebar-system-tables .sidebar-table-item")].map((li) => li.dataset.table),
      sidebarActionsSection: Boolean(document.querySelector('#shell-sidebar [data-section="actions"]')),
      topbarActionsVisible: Boolean(document.querySelector("#shell-actions-btn")?.offsetParent),
    };
  });
  // 1b. Clicking different tables in the sidebar replaces the current tab instead of splitting.
  await page.click('#shell-sidebar .sidebar-table-item[data-table="capital_geocodes"] .sidebar-table-btn');
  await page.waitForSelector(".pane #records-table", { timeout: 10000 });
  const afterFirstSidebarClick = await ws(page);
  await page.click('#shell-sidebar .sidebar-table-item[data-table="notes"] .sidebar-table-btn');
  await page.waitForFunction(() => window.marquis.workspace().panes[0]?.table === "notes", null, { timeout: 10000 });
  const afterSecondSidebarClick = await ws(page);
  out.sidebarReplace = {
    firstLen: afterFirstSidebarClick.panes.length,
    firstTable: afterFirstSidebarClick.panes[0]?.table,
    secondLen: afterSecondSidebarClick.panes.length,
    secondTable: afterSecondSidebarClick.panes[0]?.table,
  };
  await page.evaluate(() => window.marquis.openPanes([], true));
  await page.waitForFunction(() => window.marquis.workspace().chatMode === "centered", null, { timeout: 10000 });
  await page.click("#sidebar-toggle");

  // 2. Ask chat -> embeds Table + Map read-only preview cards (and survives reload)
  await page.fill("#prompt-input", "Show me capital geocodes table and map");
  await page.click("#prompt-submit");
  await page.waitForFunction(() => document.querySelectorAll("#chat-log .chat-preview-card").length >= 2, null, { timeout: 15000 });
  const cardButtons = () => page.$$eval("#chat-log .chat-preview-card", (cards) =>
    cards.map((c) => ({
      actions: [...c.querySelectorAll(".chat-preview-btn")].map((b) => b.textContent.trim()),
      hasBookmarkBtn: Boolean(c.querySelector(".bookmark-btn")),
    }))
  );
  out.cardsBeforeReload = await cardButtons();

  const bootPreviewRowsUrls = [];
  const bootPreviewMapMetaUrls = [];
  const onBootPreviewReq = (r) => {
    if (r.url().includes("/api/tables/capital_geocodes/rows")) bootPreviewRowsUrls.push(r.url());
    if (r.url().includes("/api/tables/capital_geocodes/tiles/meta")) bootPreviewMapMetaUrls.push(r.url());
  };
  page.on("request", onBootPreviewReq);
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForFunction(
    () => window.__ready === true
      && document.querySelectorAll("#chat-log .chat-preview-card").length >= 2
      && Boolean(document.querySelector("#chat-log .chat-preview-card laceleaf-table[readonly] .tt-row"))
      && Boolean(document.querySelector("#chat-log .chat-preview-card laceleaf-map .tm-meta")?.textContent?.includes("mapped")),
    null,
    { timeout: 15000 },
  );
  await page.waitForTimeout(300);
  page.off("request", onBootPreviewReq);
  out.bootPreviewRowsUrls = bootPreviewRowsUrls;
  out.bootPreviewMapMetaUrls = bootPreviewMapMetaUrls;
  out.previewDom = await page.evaluate(() => {
    const cards = [...document.querySelectorAll("#chat-log .chat-preview-card")];
    const grid = cards[0]?.querySelector("laceleaf-table[readonly]");
    const map = cards[1]?.querySelector("laceleaf-map");
    return {
      hasReadonlyGrid: Boolean(grid),
      gridRows: grid ? grid.querySelectorAll(".tt-row").length : 0,
      rowOpenBtns: grid ? grid.querySelectorAll(".row-open").length : -1,
      thMenuBtns: grid ? grid.querySelectorAll(".tabulator-header-popup-button, .th-menu").length : -1,
      thSortBtns: grid ? grid.querySelectorAll(".tabulator-col-sorter, .th-sort").length : -1,
      hasLaceleafMap: Boolean(map),
      mapMeta: map?.querySelector(".tm-meta")?.textContent?.trim() || "",
    };
  });
  out.cardsAfterReload = await cardButtons();

  // 3. Click "Open to side" on Table card -> 1 pane + Docked Left Chat
  const firstCard = page.locator("#chat-log .chat-preview-card").first();
  await firstCard.locator("button", { hasText: "Open to side" }).click();
  await page.waitForFunction(() => window.marquis.workspace().panes.length === 1 && window.marquis.workspace().chatMode === "docked", null, { timeout: 10000 });
  await page.waitForSelector(".pane #records-table", { timeout: 10000 });
  out.afterTableOpen = await page.evaluate(() => {
    const chatRect = document.querySelector("#chat-panel").getBoundingClientRect();
    const panesRect = document.querySelector("#panes").getBoundingClientRect();
    return {
      ws: window.marquis.workspace(),
      chatModeAttr: document.querySelector("#shell-app")?.dataset.chatMode,
      chatLeftOfPanes: chatRect.right <= panesRect.left + 2,
      tabs: [...document.querySelectorAll("#shell-tabbar .shell-tab")].map((t) => ({
        text: t.textContent.replace(/×/g, "").trim(),
        current: t.getAttribute("aria-current"),
      })),
    };
  });

  // Switching to [Chat] tab enters Centered Chat without closing open pane; clicking pane tab returns to Docked
  await page.click('.shell-tab[data-tab="chat"]');
  await page.waitForFunction(() => window.marquis.workspace().chatMode === "centered", null, { timeout: 5000 });
  out.chatTabFocus = await ws(page);
  await page.click('#shell-tabbar .shell-tab[data-pane-id]');
  await page.waitForFunction(() => window.marquis.workspace().chatMode === "docked", null, { timeout: 5000 });

  // 4. Click "Open to side" on Map card -> 2 panes + auto Hover Pill (unobstructed pager + scope chip)
  const secondCard = page.locator("#chat-log .chat-preview-card").nth(1);
  await secondCard.locator("button", { hasText: "Open to side" }).click();
  await page.waitForFunction(
    () => window.marquis.workspace().panes.length === 2 && window.marquis.workspace().chatMode === "hover",
    null,
    { timeout: 10000 },
  );
  await page.waitForSelector(".pane laceleaf-map", { timeout: 10000 });
  await page.waitForSelector(".pane #table-pager", { timeout: 10000 });
  await page.waitForTimeout(200);
  out.afterMapOpen = await page.evaluate(() => {
    const pillRect = document.querySelector("#chat-panel").getBoundingClientRect();
    const pagerRect = document.querySelector(".pane #table-pager").getBoundingClientRect();
    const wsRect = document.querySelector(".shell-workspace").getBoundingClientRect();
    const paneRect = document.querySelector(".pane").getBoundingClientRect();
    const promptStyle = getComputedStyle(document.querySelector("#prompt-input"));
    const chip = document.querySelector("#chat-scope-chip");
    return {
      ws: window.marquis.workspace(),
      chatModeAttr: document.querySelector("#shell-app")?.dataset.chatMode,
      hoverOpenAttr: document.querySelector("#shell-app")?.dataset.hoverOpen,
      scopeChipVisible: Boolean(chip && !chip.hidden && chip.offsetParent !== null),
      scopeChipText: chip?.textContent.trim() || "",
      pagerBottom: Math.round(pagerRect.bottom),
      pillTop: Math.round(pillRect.top),
      pagerUnobstructed: pagerRect.bottom <= pillRect.top + 1,
      paneFlushBottom: Math.abs(paneRect.bottom - wsRect.bottom) <= 1,
      hoverInputBorderless: promptStyle.borderTopWidth === "0px" && promptStyle.borderBottomWidth === "0px",
    };
  });

  // 4b. Grouped, searchable Actions Picker prefills focused table (capital_geocodes)
  await page.click("#shell-actions-btn");
  await page.waitForSelector('#shell-modal [data-modal="actions-picker"] .actions-picker-group', { timeout: 10000 });
  const pickerBeforeFilter = await page.evaluate(() => ({
    categories: [...document.querySelectorAll('#shell-modal .actions-picker-group-title')].map((el) => el.textContent.trim()),
    hasGeocode: Boolean(document.querySelector('#shell-modal [data-action="geocode"]')),
  }));
  await page.fill("#actions-picker-search", "geocode");
  await page.waitForFunction(
    () => document.querySelectorAll('#shell-modal [data-modal="actions-picker"] [data-action]').length === 1,
    null,
    { timeout: 5000 },
  );
  const pickerFiltered = await page.evaluate(() =>
    [...document.querySelectorAll('#shell-modal [data-modal="actions-picker"] [data-action]')].map((el) => el.dataset.action)
  );
  await page.click('#shell-modal [data-modal="actions-picker"] [data-action="geocode"]');
  await page.waitForSelector('#shell-modal form[data-action-name="geocode"] select[name="table"]', { timeout: 10000 });
  const geocodePrefillTable = await page.evaluate(
    () => document.querySelector('#shell-modal form[data-action-name="geocode"] select[name="table"]')?.value || ""
  );
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("#shell-modal")?.open, null, { timeout: 5000 });
  out.actionsPicker = { ...pickerBeforeFilter, pickerFiltered, geocodePrefillTable };

  // 5. Submit follow-up from Hover Pill -> Hover Popover opens while keeping 2 split panes;
  //    One-click Bookmark on chat card -> appears in Sidebar Bookmarks -> filter unfills icon -> click reopens -> x removes
  await page.fill("#prompt-input", "Summarize the northernmost capitals");
  await page.click("#prompt-submit");
  await page.waitForFunction(
    () => window.marquis.workspace().hoverOpen === true &&
      (document.querySelector("#chat-log")?.textContent || "").includes("Reykjavik"),
    null,
    { timeout: 15000 },
  );
  out.afterFollowUp = await page.evaluate(() => ({
    ws: window.marquis.workspace(),
    hoverOpenAttr: document.querySelector("#shell-app")?.dataset.hoverOpen,
    logVisible: Boolean(document.querySelector("#chat-log")?.offsetParent),
  }));

  await firstCard.hover();
  await firstCard.locator(".bookmark-btn").click();
  await page.waitForFunction(
    () => document.querySelector("#chat-log .chat-preview-card .bookmark-btn")?.getAttribute("aria-pressed") === "true"
      && document.querySelector(".pane .pane-head .bookmark-btn")?.getAttribute("aria-pressed") === "true",
    null,
    { timeout: 10000 },
  );

  // Hover popover closes on Escape, reopens cleanly, and closes on clicking outside #chat-panel.
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => window.marquis.workspace().hoverOpen === false, null, { timeout: 5000 });
  out.afterHoverEscape = await page.evaluate(() => ({
    ws: window.marquis.workspace(),
    hoverOpenAttr: document.querySelector("#shell-app")?.dataset.hoverOpen,
  }));

  await page.click("#chat-hover-expand");
  await page.waitForFunction(() => window.marquis.workspace().hoverOpen === true, null, { timeout: 5000 });
  await page.locator(".pane .pane-head").first().click();
  await page.waitForFunction(() => window.marquis.workspace().hoverOpen === false, null, { timeout: 5000 });
  out.afterHoverOutsideClick = await page.evaluate(() => ({
    ws: window.marquis.workspace(),
    hoverOpenAttr: document.querySelector("#shell-app")?.dataset.hoverOpen,
  }));

  await page.click("#sidebar-toggle");
  await page.waitForFunction(
    () => (document.querySelector('#shell-sidebar [data-section="bookmarks"]')?.textContent || "").includes("capital_geocodes"),
    null,
    { timeout: 10000 },
  );
  const bookmarksBeforeRemove = await page.locator('#shell-sidebar [data-section="bookmarks"]').innerText();

  // Changing filter in the open table pane unfills its bookmark icon.
  await page.click(".pane #filter-toggle");
  await page.waitForSelector(".pane #filter-search", { timeout: 10000 });
  await page.fill(".pane #filter-search", "Reykjavik");
  await page.press(".pane #filter-search", "Enter");
  await page.waitForFunction(
    () => document.querySelectorAll(".pane #records-table .tt-row").length === 1
      && document.querySelector(".pane .pane-head .bookmark-btn")?.getAttribute("aria-pressed") === "false",
    null,
    { timeout: 10000 },
  );
  const paneBookmarkAfterFilter = await page.getAttribute(".pane .pane-head .bookmark-btn", "aria-pressed");

  // Close the filtered table pane, then click the bookmark in the sidebar to reopen the unfiltered view.
  await page.locator(".pane .pane-close").first().click();
  await page.waitForFunction(() => window.marquis.workspace().panes.length === 1, null, { timeout: 10000 });
  await page.click('#shell-sidebar [data-section="bookmarks"] .sidebar-bookmark-row .sidebar-item-btn');
  await page.waitForFunction(
    () => window.marquis.workspace().panes.length === 2
      && document.querySelectorAll(".pane #records-table .tt-row").length >= 4
      && [...document.querySelectorAll(".pane .pane-head .bookmark-btn")].some((b) => b.getAttribute("aria-pressed") === "true"),
    null,
    { timeout: 10000 },
  );
  const reopenedBookmarkState = await page.evaluate(() => ({
    paneCount: window.marquis.workspace().panes.length,
    tablePaneSpec: window.marquis.workspace().panes.find((p) => p.as === "table") || null,
    pressedStates: [...document.querySelectorAll(".pane .pane-head .bookmark-btn")].map((b) => b.getAttribute("aria-pressed")),
  }));

  // Remove the bookmark via x in sidebar -> clears sidebar and unfills pane icon.
  await page.click('#shell-sidebar [data-section="bookmarks"] .sidebar-bookmark-delete');
  await page.waitForFunction(
    () => (document.querySelector('#shell-sidebar [data-section="bookmarks"]')?.textContent || "").includes("No bookmarks yet.")
      && [...document.querySelectorAll(".pane .pane-head .bookmark-btn")].every((b) => b.getAttribute("aria-pressed") === "false"),
    null,
    { timeout: 10000 },
  );
  out.bookmarksFlow = {
    bookmarksBeforeRemove,
    paneBookmarkAfterFilter,
    reopenedBookmarkState,
    bookmarksAfterRemove: await page.locator('#shell-sidebar [data-section="bookmarks"]').innerText(),
  };
  const tab1Id = await page.evaluate(() => window.marquis.tabId);

  // 6. Close page and open a brand-new page in the same BrowserContext -> reopens existing 2 panes
  await page.close();
  const page2 = await openPage();
  await page2.waitForFunction(() => window.marquis.workspace().panes.length === 2, null, { timeout: 10000 });
  out.reopened = await page2.evaluate((prevTabId) => ({
    sameTabId: window.marquis.tabId === prevTabId,
    ws: window.marquis.workspace(),
  }), tab1Id);

  out.errors = errors;
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => {
  console.log(JSON.stringify({ fatal: String(e?.stack || e) }));
  process.exit(1);
});
"""


def test_option1_chat_shell_layout_previews_and_persistence(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj") as rt:
        rt.bucket.add_table(
            "capital_geocodes",
            [
                {"country": country, "capital": capital, "location": laceleaf.Point(lat, lon)}
                for country, capital, lat, lon in _CAPITALS
            ],
            key="country",
            types={"location": laceleaf.Point},
        )
        rt.bucket.set_bindings("capital_geocodes", {"geo": {"kind": "geo", "column": "location"}})
        rt.bucket.add_table("notes", [{"id": 1, "body": "Field note"}], key="id")
        rt.bucket.add_table("page_text", [{"id": 1, "text": "OCR text"}], key="id")
        rt.bucket.add_table("_internal_meta", [{"id": 1, "val": "x"}], key="id")

        async def _agent_handler(turn: dict[str, Any]) -> None:
            tid = turn["id"]
            prompt = str(turn.get("prompt") or "").lower()
            if "table and map" in prompt:
                table_pane = {"kind": "table", "table": "capital_geocodes", "as": "table"}
                map_pane = {"kind": "table", "table": "capital_geocodes", "as": "map"}
                for title, pane in (("Capital geocodes", table_pane), ("Capital geocodes map", map_pane)):
                    ev = rt.store.append_event(tid, "preview", {"title": title, "pane": pane, **pane})
                    rt.events.publish("turn_event", ev)
                rt.complete_turn(tid, "Here are the capital geocodes as a table and a map.")
            else:
                rt.complete_turn(tid, "Reykjavik and Oslo are the northernmost capitals in the table.")

        rt.agent_handler = _agent_handler
        with ShellServer(rt) as srv:
            out = _run_pw(_E2E_JS, {"url": srv.url}, timeout=120)

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == [], out["errors"]

    # 1. Centered Chat at 0 panes + visible connected Tab Strip (no + button) + toggleable Sidebar
    init = out["initial"]
    assert init["ws"]["chatMode"] == "centered"
    assert init["ws"]["panes"] == []
    assert init["ws"]["sidebarOpen"] is False
    assert init["chatModeAttr"] == "centered"
    assert init["tabbarVisible"] is True
    assert init["chatTabCurrent"] == "true"
    assert init["chatTabConnected"] is True
    assert init["addTabPresent"] is False
    assert init["sidebarVisible"] is False

    sb = out["sidebarOpened"]
    assert sb["sidebarOpen"] is True and sb["visible"] is True
    assert sb["sections"] == ["bookmarks", "tables", "sources"]
    assert sb["userTables"] == ["capital_geocodes", "notes"]
    assert "capital_geocodes" in sb["tableText"]
    assert sb["shapes"] == ["Map"]
    assert sb["notesShapes"] == []
    assert sb["systemCollapsed"] is True
    assert sb["systemSummary"] == "System (2)"
    assert sb["systemTables"] == ["_internal_meta", "page_text"]
    assert sb["sidebarActionsSection"] is False
    assert sb["topbarActionsVisible"] is True
    assert out["sidebarReplace"] == {
        "firstLen": 1,
        "firstTable": "capital_geocodes",
        "secondLen": 1,
        "secondTable": "notes",
    }

    # 2. Preview cards embedded & persisted across reload (1 table rows fetch + 1 map tiles/meta fetch)
    for cards in (out["cardsBeforeReload"], out["cardsAfterReload"]):
        assert len(cards) == 2, cards
        for card in cards:
            assert card["actions"] == ["Open to side", "Open tab", "Refresh"], card
            assert "Save" not in card["actions"], card
            assert card["hasBookmarkBtn"] is True, card
    assert len(out["bootPreviewRowsUrls"]) == 1, out["bootPreviewRowsUrls"]
    assert len(out["bootPreviewMapMetaUrls"]) == 1, out["bootPreviewMapMetaUrls"]
    pdom = out["previewDom"]
    assert pdom["hasReadonlyGrid"] is True and pdom["gridRows"] == 4, pdom
    assert pdom["rowOpenBtns"] == 0 and pdom["thMenuBtns"] == 0 and pdom["thSortBtns"] == 0, pdom
    assert pdom["hasLaceleafMap"] is True and "mapped" in pdom["mapMeta"], pdom

    # 3. 1 pane -> Docked Left Chat; [Chat] tab focuses Centered Chat without closing pane
    t_open = out["afterTableOpen"]
    assert len(t_open["ws"]["panes"]) == 1
    assert t_open["ws"]["chatMode"] == "docked" and t_open["chatModeAttr"] == "docked"
    assert t_open["chatLeftOfPanes"] is True
    assert len(t_open["tabs"]) == 2
    assert t_open["tabs"][0] == {"text": "Chat", "current": "false"}
    assert "capital_geocodes" in t_open["tabs"][1]["text"] and t_open["tabs"][1]["current"] == "true"
    assert out["chatTabFocus"]["chatMode"] == "centered" and len(out["chatTabFocus"]["panes"]) == 1

    # 4. 2 panes -> auto Hover Pill with scope chip & unobstructed table pager
    m_open = out["afterMapOpen"]
    assert len(m_open["ws"]["panes"]) == 2
    assert m_open["ws"]["chatMode"] == "hover" and m_open["chatModeAttr"] == "hover"
    assert m_open["ws"]["hoverOpen"] is False and m_open["hoverOpenAttr"] == "false"
    assert m_open["scopeChipVisible"] is True
    assert "capital_geocodes" in m_open["scopeChipText"]
    assert m_open["pagerUnobstructed"] is True, (m_open["pagerBottom"], m_open["pillTop"])
    assert m_open["paneFlushBottom"] is True
    assert m_open["hoverInputBorderless"] is True

    # 4b. Grouped, searchable Actions Picker prefills focused table
    ap = out["actionsPicker"]
    assert "Geo & Vision" in ap["categories"] and "Documents & OCR" in ap["categories"], ap["categories"]
    assert ap["hasGeocode"] is True
    assert ap["pickerFiltered"] == ["geocode"]
    assert ap["geocodePrefillTable"] == "capital_geocodes"

    # 5. Follow-up from Hover Pill opens Hover Popover without closing panes; Escape & outside click close it; Bookmarks flow
    fu = out["afterFollowUp"]
    assert fu["ws"]["chatMode"] == "hover" and fu["ws"]["hoverOpen"] is True and fu["hoverOpenAttr"] == "true"
    assert fu["logVisible"] is True
    assert len(fu["ws"]["panes"]) == 2
    assert out["afterHoverEscape"]["ws"]["chatMode"] == "hover"
    assert out["afterHoverEscape"]["ws"]["hoverOpen"] is False
    assert out["afterHoverEscape"]["hoverOpenAttr"] == "false"
    assert out["afterHoverOutsideClick"]["ws"]["chatMode"] == "hover"
    assert out["afterHoverOutsideClick"]["ws"]["hoverOpen"] is False
    assert out["afterHoverOutsideClick"]["hoverOpenAttr"] == "false"
    bm = out["bookmarksFlow"]
    assert "capital_geocodes" in bm["bookmarksBeforeRemove"], bm
    assert bm["paneBookmarkAfterFilter"] == "false", bm
    assert bm["reopenedBookmarkState"]["paneCount"] == 2, bm
    assert bm["reopenedBookmarkState"]["tablePaneSpec"] == {"kind": "table", "table": "capital_geocodes", "as": "table"}, bm
    assert "true" in bm["reopenedBookmarkState"]["pressedStates"], bm
    assert "No bookmarks yet." in bm["bookmarksAfterRemove"], bm

    # 6. Fresh page in same BrowserContext reopens existing 2 panes from localStorage
    re = out["reopened"]
    assert re["sameTabId"] is False
    assert len(re["ws"]["panes"]) == 2
    assert [(p["kind"], p.get("table"), p.get("as")) for p in re["ws"]["panes"]] == [
        ("table", "capital_geocodes", "map"),
        ("table", "capital_geocodes", "table"),
    ]
    assert re["ws"]["chatMode"] == "hover"


_TAB_ISOLATION_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox"],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(() => {
    window.EventSource = class extends EventSource {
      constructor(...args) {
        super(...args);
        window.__lastEs = this;
      }
    };
  });
  const errors = [];
  const watch = (page) => {
    page.on("pageerror", (e) => errors.push(e?.message || String(e)));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  };
  const openPage = async () => {
    const page = await ctx.newPage();
    watch(page);
    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
    return page;
  };
  const ws = (page) => page.evaluate(() => window.marquis.workspace());

  const page = await openPage();
  await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "notes", as: "table", filter: { q: "SecretA" } }]));
  await page.waitForSelector("#records-table .tt-row", { timeout: 10000 });
  const parentBeforeReload = await ws(page);

  // True reload preserves tab_id and panes.
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  const parentAfterReload = await ws(page);

  // Separate new page gets a distinct tab_id and reopens panes from localStorage.
  const fresh = await openPage();
  const freshWs = await ws(fresh);
  await fresh.close();

  // window.open(..., "_blank") clones sessionStorage in Chromium, but must allocate a fresh tab_id.
  const popupPromise = page.waitForEvent("popup");
  await page.evaluate(() => { window.open(location.href, "_blank"); });
  const child = await popupPromise;
  watch(child);
  await child.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  const childInitial = await ws(child);

  // A ui_command targeted at the parent tab_id must be ignored by the child tab.
  await child.evaluate((parentTabId) => {
    window.__lastEs.dispatchEvent(new MessageEvent("ui_command", {
      data: JSON.stringify({ tab_id: parentTabId, command: "open_panes", args: { panes: [], replace: true } }),
    }));
  }, parentBeforeReload.tab_id);
  const childAfterParentCmd = await ws(child);

  // A ui_command targeted at the child's own tab_id must still apply.
  await child.evaluate((childTabId) => {
    window.__lastEs.dispatchEvent(new MessageEvent("ui_command", {
      data: JSON.stringify({ tab_id: childTabId, command: "open_panes", args: { panes: [], replace: true } }),
    }));
  }, childInitial.tab_id);
  const childAfterOwnCmd = await ws(child);

  // Reloading the child preserves its own newly allocated tab_id.
  await child.reload({ waitUntil: "domcontentloaded" });
  await child.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  const childAfterReload = await ws(child);
  await child.close();

  console.log(JSON.stringify({
    parentBeforeReload,
    parentAfterReload,
    freshWs,
    childInitial,
    childAfterParentCmd,
    childAfterOwnCmd,
    childAfterReload,
    errors,
  }));
  await browser.close();
})().catch((e) => {
  console.log(JSON.stringify({ fatal: String(e?.stack || e) }));
  process.exit(1);
});
"""


def test_window_open_allocates_fresh_tab_id_and_ignores_parent_ui_commands(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj_tab") as rt:
        rt.bucket.add_table("notes", [{"id": 1, "body": "SecretA"}], key="id")
        with ShellServer(rt) as srv:
            out = _run_pw(_TAB_ISOLATION_JS, {"url": srv.url}, timeout=60)

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == [], out["errors"]

    parent_a = out["parentBeforeReload"]
    parent_r = out["parentAfterReload"]
    fresh = out["freshWs"]
    child_init = out["childInitial"]
    child_parent_cmd = out["childAfterParentCmd"]
    child_own_cmd = out["childAfterOwnCmd"]
    child_reloaded = out["childAfterReload"]

    # True reload preserves tab_id and panes.
    assert parent_r["tab_id"] == parent_a["tab_id"]
    assert parent_r["panes"] == parent_a["panes"]

    # Brand-new tab gets a fresh tab_id and reopens panes from localStorage.
    assert fresh["tab_id"] != parent_a["tab_id"]
    assert fresh["panes"] == parent_a["panes"]

    # window.open(..., "_blank") gets a fresh tab_id and ignores parent ui_command.
    assert child_init["tab_id"] != parent_a["tab_id"]
    assert child_init["panes"] == parent_a["panes"]
    assert child_parent_cmd["panes"] == parent_a["panes"]

    # Child obeys ui_command targeting its own tab_id and keeps its tab_id on reload.
    assert child_own_cmd["panes"] == []
    assert child_reloaded["tab_id"] == child_init["tab_id"]
    assert child_reloaded["tab_id"] != parent_a["tab_id"]


_PROJECT_SWITCH_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox"],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(() => {
    window.EventSource = class extends EventSource {
      constructor(...args) {
        super(...args);
        window.__lastEs = this;
      }
    };
  });
  const errors = [];
  const page = await ctx.newPage();
  page.on("pageerror", (e) => errors.push(e?.message || String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

  let routeToB = false;
  await page.route("**/api/**", async (route) => {
    if (!routeToB) return route.continue();
    const u = new URL(route.request().url());
    if (u.pathname.includes("events")) return route.continue();
    const r = await route.fetch({ url: cfg.other + u.pathname + u.search });
    await route.fulfill({ response: r });
  });

  const ws = () => page.evaluate(() => window.marquis.workspace());
  const storageSnapshot = () => page.evaluate(({ keyA, keyB }) => ({
    legacySession: sessionStorage.getItem("marquis.workspace"),
    sessionA: sessionStorage.getItem(`marquis.workspace:${keyA}`),
    localA: localStorage.getItem(`marquis.workspace:${keyA}`),
    sessionB: sessionStorage.getItem(`marquis.workspace:${keyB}`),
    localB: localStorage.getItem(`marquis.workspace:${keyB}`),
  }), { keyA: cfg.keyA, keyB: cfg.keyB });

  await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

  // Open a filtered pane and select a row on Project A.
  await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "notes", as: "table", filter: { q: "SecretA" } }]));
  await page.waitForSelector("#records-table .tt-row", { timeout: 10000 });
  await page.evaluate((k) => window.marquis.selectRow("notes", k), cfg.rowA);
  await page.waitForFunction((k) => window.marquis.workspace().selection?.key === k, cfg.rowA, { timeout: 10000 });
  const projAInitial = await ws();
  const storageAfterA = await storageSnapshot();

  // Plant a legacy unscoped sessionStorage key to verify boot removes it and never restores it.
  await page.evaluate(() => {
    sessionStorage.setItem("marquis.workspace", JSON.stringify({
      panes: [{ kind: "table", table: "notes", as: "table", filter: { q: "LegacyLeak" } }],
      focus: 0,
      arr: null,
      sel: null,
    }));
  });

  // 1. Reload project switch on same origin (Project A -> Project B).
  const reloadUrls = [];
  const onReqReload = (r) => { if (r.url().includes("/notes/rows")) reloadUrls.push(r.url()); };
  page.on("request", onReqReload);
  routeToB = true;
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  await page.waitForTimeout(350);
  page.off("request", onReqReload);
  const afterReloadB = await ws();
  const storageAfterReloadB = await storageSnapshot();

  // 2. Return to Project A and clear Project B storage so B is completely fresh.
  routeToB = false;
  await page.evaluate((keyB) => {
    sessionStorage.removeItem(`marquis.workspace:${keyB}`);
    localStorage.removeItem(`marquis.workspace:${keyB}`);
  }, cfg.keyB);
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  await page.waitForSelector("#records-table .tt-row", { timeout: 10000 });
  await page.waitForFunction((k) => window.marquis.workspace().selection?.key === k, cfg.rowA, { timeout: 10000 });

  // 2b. Verify same-project reconnect preserves composer draft & attachment, then live switch clears them.
  await page.fill("#prompt-input", "Draft A");
  await page.setInputFiles("#chat-attach-input", {
    name: "A.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("project A attachment"),
  });
  await page.waitForSelector(".chat-attachment-remove", { timeout: 5000 });
  await page.evaluate(() => {
    window.__lastEs.dispatchEvent(new MessageEvent("ready", { data: "{}" }));
  });
  await page.waitForTimeout(300);
  const sameProjectReconnect = await page.evaluate(() => ({
    draft: document.querySelector("#prompt-input")?.value || "",
    attachments: Array.from(document.querySelectorAll(".chat-attachment-chip")).map((el) => el.textContent.trim()),
  }));

  // 3. Live reconnect project switch (Project A -> fresh Project B WITHOUT page reload).
  const liveUrls = [];
  const onReqLive = (r) => { if (r.url().includes("/notes/rows")) liveUrls.push(r.url()); };
  page.on("request", onReqLive);
  routeToB = true;
  await page.evaluate(() => {
    window.__lastEs.dispatchEvent(new MessageEvent("ready", { data: "{}" }));
  });
  await page.waitForFunction(
    () => window.marquis.workspace().panes.length === 0 && window.marquis.workspace().selection === null,
    null,
    { timeout: 10000 },
  );
  await page.waitForTimeout(350);
  page.off("request", onReqLive);
  const afterLiveB = await ws();
  const storageAfterLiveB = await storageSnapshot();
  const liveBDom = await page.evaluate(() => ({
    paneCount: document.querySelectorAll("#panes .pane").length,
    selbar: document.querySelector("#selbar")?.textContent?.trim() || "",
    draft: document.querySelector("#prompt-input")?.value || "",
    attachments: Array.from(document.querySelectorAll(".chat-attachment-chip")).map((el) => el.textContent.trim()),
  }));

  // 4. Open Project B's own filtered pane, then live-switch back to Project A and verify both stay isolated.
  await page.evaluate(() => window.marquis.openPanes([{ kind: "table", table: "notes", as: "table", filter: { q: "OtherB" } }]));
  await page.waitForSelector("#records-table .tt-row", { timeout: 10000 });
  routeToB = false;
  await page.evaluate(() => {
    window.__lastEs.dispatchEvent(new MessageEvent("ready", { data: "{}" }));
  });
  await page.waitForFunction(
    () => window.marquis.workspace().panes[0]?.filter?.q === "SecretA",
    null,
    { timeout: 10000 },
  );
  await page.waitForTimeout(350);
  const afterLiveBackToA = await ws();
  const storageAfterLiveBackToA = await storageSnapshot();

  console.log(JSON.stringify({
    projAInitial,
    storageAfterA,
    reloadUrls,
    afterReloadB,
    storageAfterReloadB,
    sameProjectReconnect,
    liveUrls,
    afterLiveB,
    storageAfterLiveB,
    liveBDom,
    afterLiveBackToA,
    storageAfterLiveBackToA,
    errors,
  }));
  await browser.close();
})().catch((e) => {
  console.log(JSON.stringify({ fatal: String(e?.stack || e) }));
  process.exit(1);
});
"""


def test_project_switch_on_same_origin_isolates_workspace_on_reload_and_live_reconnect(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj_a") as rt_a, ShellRuntime(tmp_path / "proj_b") as rt_b:
        rt_a.bucket.add_table("notes", [{"id": 1, "body": "SecretA"}], key="id")
        rt_b.bucket.add_table("notes", [{"id": 1, "body": "OtherB"}], key="id")
        row_a = rt_a.bucket.sql("SELECT unit_ref FROM notes WHERE id = 1").fetchone()[0]
        with ShellServer(rt_a) as srv_a, ShellServer(rt_b) as srv_b:
            out = _run_pw(
                _PROJECT_SWITCH_JS,
                {
                    "url": srv_a.url,
                    "other": srv_b.url.rstrip("/"),
                    "keyA": rt_a.project_key,
                    "keyB": rt_b.project_key,
                    "rowA": row_a,
                },
                timeout=90,
            )

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == [], out["errors"]

    # Project A never writes to the unscoped sessionStorage key.
    assert out["storageAfterA"]["legacySession"] is None
    assert "SecretA" in (out["storageAfterA"]["sessionA"] or "")
    assert "SecretA" in (out["storageAfterA"]["localA"] or "")

    # 1. Reload project switch does not leak Project A or legacy unscoped state into Project B.
    assert out["afterReloadB"]["panes"] == []
    assert out["afterReloadB"]["selection"] is None
    assert out["afterReloadB"]["chatMode"] == "centered"
    assert out["reloadUrls"] == []
    assert out["storageAfterReloadB"]["legacySession"] is None
    assert "SecretA" not in (out["storageAfterReloadB"]["sessionB"] or "")
    assert "SecretA" not in (out["storageAfterReloadB"]["localB"] or "")
    assert "LegacyLeak" not in (out["storageAfterReloadB"]["sessionB"] or "")
    assert "LegacyLeak" not in (out["storageAfterReloadB"]["localB"] or "")

    # 2. Same-project reconnect keeps draft/attachments; live project switch clears panes, selection, draft, and attachments.
    assert out["sameProjectReconnect"]["draft"] == "Draft A"
    assert any("A.txt" in chip for chip in out["sameProjectReconnect"]["attachments"])
    assert out["afterLiveB"]["panes"] == []
    assert out["afterLiveB"]["selection"] is None
    assert out["afterLiveB"]["chatMode"] == "centered"
    assert out["liveUrls"] == []
    assert out["liveBDom"]["paneCount"] == 0
    assert out["liveBDom"]["selbar"] == "Nothing selected."
    assert out["liveBDom"]["draft"] == ""
    assert out["liveBDom"]["attachments"] == []
    assert out["storageAfterLiveB"]["sessionB"] is None
    assert out["storageAfterLiveB"]["localB"] is None
    assert "SecretA" in (out["storageAfterLiveB"]["sessionA"] or "")

    # 3. Live reconnect back to Project A restores A's scoped workspace and leaves B's saved workspace intact.
    assert out["afterLiveBackToA"]["panes"] == out["projAInitial"]["panes"]
    assert "OtherB" in (out["storageAfterLiveBackToA"]["localB"] or "")
    assert "SecretA" not in (out["storageAfterLiveBackToA"]["localB"] or "")


_PREVIEW_ISOLATION_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const BLANK_PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox", "--use-gl=angle", "--use-angle=swiftshader"],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(() => {
    window.EventSource = class extends EventSource {
      constructor(...args) {
        super(...args);
        window.__lastEs = this;
      }
    };
  });
  const page = await ctx.newPage();
  const errors = [];
  let proxyToB = false;
  let projBRowsReqs = 0;
  let projBMapMetaReqs = 0;
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.route("https://tile.openstreetmap.org/**", (route) => route.fulfill({ status: 200, contentType: "image/png", body: BLANK_PNG }));

  await page.route("**/api/**", async (route) => {
    if (!proxyToB) return route.continue();
    const u = new URL(route.request().url());
    if (u.pathname.includes("events")) return route.continue();
    const target = `${cfg.other}${u.pathname}${u.search}`;
    if (u.pathname === "/api/tables/notes/rows") {
      projBRowsReqs += 1;
      await new Promise((r) => setTimeout(r, 600));
    }
    if (u.pathname === "/api/tables/sites/tiles/meta") projBMapMetaReqs += 1;
    const resp = await route.fetch({ url: target });
    await route.fulfill({ response: resp });
  });
  await page.route("**/laceleaf/**", async (route) => {
    if (!proxyToB) return route.continue();
    const u = new URL(route.request().url());
    const target = `${cfg.other}${u.pathname}${u.search}`;
    const resp = await route.fetch({ url: target });
    await route.fulfill({ response: resp });
  });

  await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  await page.waitForFunction(
    () => (document.querySelector('#chat-log .chat-preview-card[data-preview-table="notes"]')?.innerText || "").includes("SecretA-Preview")
      && (document.querySelector('#chat-log .chat-preview-card[data-preview-table="sites"] laceleaf-map .tm-meta')?.textContent || "").includes("1 mapped"),
    null,
    { timeout: 15000 },
  );
  const beforeSwitchText = await page.locator('#chat-log .chat-preview-card[data-preview-table="notes"]').innerText();
  const beforeMap = await page.evaluate(() => {
    const card = document.querySelector('#chat-log .chat-preview-card[data-preview-table="sites"]');
    return {
      tmMeta: card?.querySelector("laceleaf-map .tm-meta")?.textContent?.trim() || "",
      coverage: card?.querySelector(".chat-preview-coverage")?.textContent?.trim() || "",
    };
  });

  // Record every #chat-log mutation after switching to Project B while B's /rows is delayed 600ms.
  await page.evaluate(() => {
    window.__seenDuringSwitch = [];
    window.__obs = new MutationObserver(() => {
      const card = document.querySelector('#chat-log .chat-preview-card[data-preview-table="notes"]');
      window.__seenDuringSwitch.push(card ? card.innerText : "");
    });
    window.__obs.observe(document.getElementById("chat-log"), { subtree: true, childList: true, characterData: true });
  });

  proxyToB = true;
  await page.evaluate(() => window.__lastEs.dispatchEvent(new MessageEvent("ready", { data: "{}" })));
  await page.waitForFunction(
    () => (document.querySelector('#chat-log .chat-preview-card[data-preview-table="notes"]')?.innerText || "").includes("FreshB-Preview")
      && (document.querySelector('#chat-log .chat-preview-card[data-preview-table="sites"] laceleaf-map .tm-meta')?.textContent || "").includes("3 mapped")
      && (document.querySelector('#chat-log .chat-preview-card[data-preview-table="sites"] .chat-preview-coverage')?.textContent || "").includes("3 mapped"),
    null,
    { timeout: 15000 },
  );
  await page.waitForTimeout(200);

  const result = await page.evaluate(() => {
    window.__obs?.disconnect();
    const mapCard = document.querySelector('#chat-log .chat-preview-card[data-preview-table="sites"]');
    return {
      seenDuringSwitch: window.__seenDuringSwitch,
      finalText: document.querySelector('#chat-log .chat-preview-card[data-preview-table="notes"]')?.innerText || "",
      afterMap: {
        tmMeta: mapCard?.querySelector("laceleaf-map .tm-meta")?.textContent?.trim() || "",
        coverage: mapCard?.querySelector(".chat-preview-coverage")?.textContent?.trim() || "",
      },
    };
  });

  console.log(JSON.stringify({ errors, beforeSwitchText, beforeMap, projBRowsReqs, projBMapMetaReqs, ...result }));
  await browser.close();
})().catch((e) => {
  console.log(JSON.stringify({ fatal: String(e?.stack || e) }));
  process.exit(1);
});
"""


def test_preview_cache_isolates_same_named_table_across_live_project_switch(tmp_path: Path) -> None:
    pane = {"kind": "table", "table": "notes", "as": "table"}
    map_pane = {"kind": "table", "table": "sites", "as": "map"}
    with ShellRuntime(tmp_path / "proj_a") as rt_a, ShellRuntime(tmp_path / "proj_b") as rt_b:
        rt_a.bucket.add_table("notes", [{"id": 1, "body": "SecretA-Preview"}], key="id")
        rt_b.bucket.add_table("notes", [{"id": 1, "body": "FreshB-Preview"}], key="id")
        rt_a.bucket.add_table(
            "sites",
            [{"country": c, "location": laceleaf.Point(lat, lon)} for c, _, lat, lon in _CAPITALS[:1]],
            key="country",
            types={"location": laceleaf.Point},
        )
        rt_a.bucket.set_bindings("sites", {"geo": {"kind": "geo", "column": "location"}})
        rt_b.bucket.add_table(
            "sites",
            [{"country": c, "location": laceleaf.Point(lat, lon)} for c, _, lat, lon in _CAPITALS[:3]],
            key="country",
            types={"location": laceleaf.Point},
        )
        rt_b.bucket.set_bindings("sites", {"geo": {"kind": "geo", "column": "location"}})
        t_a = rt_a.store.create_turn(prompt="Show notes and sites A")
        rt_a.store.append_event(t_a["id"], "preview", {"title": "Notes", "pane": pane, **pane})
        rt_a.store.append_event(t_a["id"], "preview", {"title": "Sites", "pane": map_pane, **map_pane})
        rt_a.complete_turn(t_a["id"], "Notes and sites from A.")
        t_b = rt_b.store.create_turn(prompt="Show notes and sites B")
        rt_b.store.append_event(t_b["id"], "preview", {"title": "Notes", "pane": pane, **pane})
        rt_b.store.append_event(t_b["id"], "preview", {"title": "Sites", "pane": map_pane, **map_pane})
        rt_b.complete_turn(t_b["id"], "Notes and sites from B.")
        with ShellServer(rt_a) as srv_a, ShellServer(rt_b) as srv_b:
            out = _run_pw(
                _PREVIEW_ISOLATION_JS,
                {"url": srv_a.url, "other": srv_b.url.rstrip("/")},
                timeout=90,
            )

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == [], out["errors"]
    assert "SecretA-Preview" in out["beforeSwitchText"]
    assert all("SecretA-Preview" not in snap for snap in out["seenDuringSwitch"]), out["seenDuringSwitch"]
    assert "FreshB-Preview" in out["finalText"]
    assert "SecretA-Preview" not in out["finalText"]
    assert out["projBRowsReqs"] == 1, out["projBRowsReqs"]
    assert "1 mapped" in out["beforeMap"]["tmMeta"] and "1 mapped" in out["beforeMap"]["coverage"], out["beforeMap"]
    assert out["projBMapMetaReqs"] >= 1, out["projBMapMetaReqs"]
    assert "3 mapped" in out["afterMap"]["tmMeta"] and "3 mapped" in out["afterMap"]["coverage"], out["afterMap"]


_DOCKVIEW_E2E_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const BLANK_PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox", "--use-gl=angle", "--use-angle=swiftshader"],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  await page.route("https://tile.openstreetmap.org/**", (route) => route.fulfill({ status: 200, contentType: "image/png", body: BLANK_PNG }));
  const errors = [];
  page.on("pageerror", (e) => errors.push(e?.message || String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

  const paneWidths = () => page.evaluate(() => {
    const panes = [...document.querySelectorAll("#panes .pane")];
    return panes.map((el) => {
      const r = el.getBoundingClientRect();
      return { id: el.dataset.pane, left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width), height: Math.round(r.height) };
    }).sort((a, b) => a.left - b.left);
  });

  await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });

  // 1. Mount .dv-dockview inside #panes with 2 side-by-side panes.
  await page.evaluate(() => window.marquis.openPanes([
    { kind: "table", table: "notes", as: "table" },
    { kind: "table", table: "capital_geocodes", as: "map" },
  ]));
  await page.waitForSelector("#panes .dv-dockview", { timeout: 10000 });
  await page.waitForSelector("#panes .pane #records-table", { timeout: 10000 });
  await page.waitForSelector("#panes .pane laceleaf-map .tm-meta", { timeout: 10000 });
  await page.waitForTimeout(200);

  const initial = await page.evaluate(() => ({
    hasDockview: Boolean(document.querySelector("#panes .dv-dockview")),
    groupCount: document.querySelectorAll("#panes .dv-groupview").length,
    sashCount: document.querySelectorAll("#panes .dv-sash.dv-enabled").length,
    ws: window.marquis.workspace(),
  }));
  const mapMetaCheck = await page.evaluate(() => {
    const map = document.querySelector("#panes .pane laceleaf-map");
    const body = map?.closest(".pane-body");
    const stage = map?.querySelector(".tm-stage");
    const meta = map?.querySelector(".tm-meta");
    if (!map || !body || !stage || !meta) return null;
    const br = body.getBoundingClientRect();
    const sr = stage.getBoundingClientRect();
    const mr = meta.getBoundingClientRect();
    return {
      stageH: Math.round(sr.height),
      metaH: Math.round(mr.height),
      metaW: Math.round(mr.width),
      metaInsideBody: mr.height > 0 && mr.top >= br.top - 1 && mr.bottom <= br.bottom + 1,
    };
  });
  const beforeDrag = await paneWidths();

  // 2. Drag the Dockview split sash to resize left/right panes and verify persistence across reload.
  const sashRect = await page.evaluate(() => {
    const sash = document.querySelector("#panes .dv-sash.dv-enabled");
    const r = sash?.getBoundingClientRect();
    return r ? { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height } : null;
  });
  if (!sashRect) throw new Error("No enabled Dockview sash found");

  await page.mouse.move(sashRect.x, sashRect.y);
  await page.mouse.down();
  await page.mouse.move(sashRect.x - 240, sashRect.y, { steps: 10 });
  await page.mouse.up();
  await page.waitForTimeout(200);
  const afterDrag = await paneWidths();

  const savedStorage = await page.evaluate((key) => {
    const raw = sessionStorage.getItem(`marquis.workspace:${key}`);
    return {
      legacy: sessionStorage.getItem("marquis.workspace"),
      parsed: raw ? JSON.parse(raw) : null,
    };
  }, cfg.projectKey);

  // 3. [Chat] tab (display: none on #panes) -> back to panes preserves split widths without 0x0 collapse.
  await page.click('.shell-tab[data-tab="chat"]');
  await page.waitForFunction(() => window.marquis.workspace().chatMode === "centered", null, { timeout: 5000 });
  await page.waitForTimeout(150);
  const panesDisplayWhileChat = await page.evaluate(() => getComputedStyle(document.querySelector("#panes")).display);

  await page.click('#shell-tabbar .shell-tab[data-pane-id]');
  await page.waitForFunction(() => window.marquis.workspace().chatMode === "hover", null, { timeout: 5000 });
  await page.waitForTimeout(200);
  const afterChatToggle = await paneWidths();

  // Reload page -> split widths restored from project-scoped layout.
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  await page.waitForSelector("#panes .pane #records-table", { timeout: 10000 });
  await page.waitForSelector("#panes .pane laceleaf-map", { timeout: 10000 });
  await page.waitForTimeout(250);
  const afterReload = await paneWidths();

  // Replacing focused left pane via sidebar preserves the resized split widths.
  await page.click("#panes .pane .pane-head");
  await page.click("#sidebar-toggle");
  await page.waitForSelector('#shell-sidebar .sidebar-table-item[data-table="extra"] .sidebar-table-btn', { timeout: 10000 });
  await page.click('#shell-sidebar .sidebar-table-item[data-table="extra"] .sidebar-table-btn');
  await page.waitForFunction(() => window.marquis.workspace().panes.some((p) => p.table === "extra"), null, { timeout: 10000 });
  await page.click("#sidebar-toggle");
  await page.waitForTimeout(200);
  const afterReplace = await paneWidths();

  // 4. Closing a panel via Dockview's own tab close button updates ws.panes and returns to docked chat mode.
  await page.locator("#panes .dv-default-tab-action").last().click();
  await page.waitForFunction(
    () => window.marquis.workspace().panes.length === 1 && window.marquis.workspace().chatMode === "docked",
    null,
    { timeout: 10000 },
  );
  await page.waitForTimeout(150);
  const afterClose = await page.evaluate((key) => {
    const raw = sessionStorage.getItem(`marquis.workspace:${key}`);
    const parsed = raw ? JSON.parse(raw) : null;
    const countEmptyLeaves = (node) => {
      if (!node || typeof node !== "object") return 0;
      if (node.type === "branch") return (node.data || []).reduce((n, c) => n + countEmptyLeaves(c), 0);
      if (node.type === "leaf") return Array.isArray(node.data?.views) && node.data.views.length > 0 ? 0 : 1;
      return 0;
    };
    return {
      ws: window.marquis.workspace(),
      paneCount: document.querySelectorAll("#panes .pane").length,
      dvTabCount: document.querySelectorAll("#panes .dv-tab").length,
      groupCount: document.querySelectorAll("#panes .dv-groupview").length,
      savedEmptyLeaves: countEmptyLeaves(parsed?.layout?.grid?.root),
    };
  }, cfg.projectKey);

  // Reload AFTER closing via Dockview × -> must restore cleanly with zero empty ghost groups.
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
  await page.waitForSelector("#panes .pane", { timeout: 10000 });
  await page.waitForTimeout(200);
  const afterCloseReload = await page.evaluate(() => ({
    ws: window.marquis.workspace(),
    paneCount: document.querySelectorAll("#panes .pane").length,
    dvTabCount: document.querySelectorAll("#panes .dv-tab").length,
    groupCount: document.querySelectorAll("#panes .dv-groupview").length,
  }));

  // 5. Narrow window (640x800) with 4 open panes: all 4 fit inside the viewport width without clipping.
  await page.setViewportSize({ width: 640, height: 800 });
  await page.evaluate(() => window.marquis.openPanes([
    { kind: "table", table: "notes", as: "table" },
    { kind: "table", table: "extra", as: "table" },
    { kind: "table", table: "capital_geocodes", as: "table" },
    { kind: "table", table: "notes", as: "table" },
  ]));
  await page.waitForFunction(() => document.querySelectorAll("#panes .dv-groupview").length === 4, null, { timeout: 10000 });
  await page.waitForTimeout(250);
  const narrowFour = await page.evaluate(() => {
    const panes = [...document.querySelectorAll("#panes .dv-groupview")]
      .map((g) => g.getBoundingClientRect())
      .sort((a, b) => a.left - b.left);
    return {
      count: panes.length,
      maxRight: Math.round(Math.max(...panes.map((r) => r.right))),
      minWidth: Math.round(Math.min(...panes.map((r) => r.width))),
      vw: window.innerWidth,
    };
  });

  console.log(JSON.stringify({
    errors,
    initial,
    mapMetaCheck,
    beforeDrag,
    afterDrag,
    hasSavedLayout: Boolean(savedStorage.parsed?.layout?.grid?.root),
    legacyKey: savedStorage.legacy,
    panesDisplayWhileChat,
    afterChatToggle,
    afterReload,
    afterReplace,
    afterClose,
    afterCloseReload,
    narrowFour,
  }));
  await browser.close();
})().catch((e) => {
  console.log(JSON.stringify({ fatal: String(e?.stack || e) }));
  process.exit(1);
});
"""


def test_dockview_split_resize_close_and_narrow_viewport(tmp_path: Path) -> None:
    with ShellRuntime(tmp_path / "proj_dv") as rt:
        rt.bucket.add_table(
            "capital_geocodes",
            [
                {"country": country, "capital": capital, "location": laceleaf.Point(lat, lon)}
                for country, capital, lat, lon in _CAPITALS
            ],
            key="country",
            types={"location": laceleaf.Point},
        )
        rt.bucket.set_bindings("capital_geocodes", {"geo": {"kind": "geo", "column": "location"}})
        rt.bucket.add_table("notes", [{"id": 1, "body": "Alpha note"}], key="id")
        rt.bucket.add_table("extra", [{"id": 1, "body": "Beta extra"}], key="id")
        with ShellServer(rt) as srv:
            out = _run_pw(_DOCKVIEW_E2E_JS, {"url": srv.url, "projectKey": rt.project_key}, timeout=120)

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == [], out["errors"]

    # 1. Dockview mounts inside #panes with 2 side-by-side panes and visible map .tm-meta bar.
    assert out["initial"]["hasDockview"] is True
    assert out["initial"]["groupCount"] == 2
    assert out["initial"]["sashCount"] >= 1
    assert out["mapMetaCheck"] is not None
    assert out["mapMetaCheck"]["stageH"] >= 100, out["mapMetaCheck"]
    assert out["mapMetaCheck"]["metaH"] > 0 and out["mapMetaCheck"]["metaInsideBody"] is True, out["mapMetaCheck"]
    assert len(out["beforeDrag"]) == 2
    assert out["beforeDrag"][0]["right"] <= out["beforeDrag"][1]["left"] + 4, out["beforeDrag"]
    assert abs(out["beforeDrag"][0]["width"] - out["beforeDrag"][1]["width"]) <= 20, out["beforeDrag"]

    # 2. Dragging Dockview split sash resizes panes and persists layout under project-scoped key.
    assert out["afterDrag"][0]["width"] <= out["beforeDrag"][0]["width"] - 150, (out["beforeDrag"], out["afterDrag"])
    assert out["afterDrag"][1]["width"] >= out["beforeDrag"][1]["width"] + 150, (out["beforeDrag"], out["afterDrag"])
    assert out["hasSavedLayout"] is True
    assert out["legacyKey"] is None

    # 3. [Chat] tab (display: none) -> back to panes preserves split widths without 0x0 collapse.
    assert out["panesDisplayWhileChat"] == "none"
    assert abs(out["afterChatToggle"][0]["width"] - out["afterDrag"][0]["width"]) <= 8, (out["afterDrag"], out["afterChatToggle"])
    assert abs(out["afterChatToggle"][1]["width"] - out["afterDrag"][1]["width"]) <= 8, (out["afterDrag"], out["afterChatToggle"])

    # Reload restores persisted split proportions.
    assert abs(out["afterReload"][0]["width"] - out["afterDrag"][0]["width"]) <= 12, (out["afterDrag"], out["afterReload"])
    assert abs(out["afterReload"][1]["width"] - out["afterDrag"][1]["width"]) <= 12, (out["afterDrag"], out["afterReload"])

    # Replacing focused pane preserves resized split proportions.
    assert abs(out["afterReplace"][0]["width"] - out["afterDrag"][0]["width"]) <= 12, (out["afterDrag"], out["afterReplace"])
    assert abs(out["afterReplace"][1]["width"] - out["afterDrag"][1]["width"]) <= 12, (out["afterDrag"], out["afterReplace"])

    # 4. Closing panel via Dockview tab close updates ws.panes, returns to docked chat mode, and leaves zero ghost groups on reload.
    assert len(out["afterClose"]["ws"]["panes"]) == 1
    assert out["afterClose"]["ws"]["chatMode"] == "docked"
    assert out["afterClose"]["paneCount"] == 1
    assert out["afterClose"]["dvTabCount"] == 1
    assert out["afterClose"]["groupCount"] == 1
    assert out["afterClose"]["savedEmptyLeaves"] == 0, out["afterClose"]
    assert len(out["afterCloseReload"]["ws"]["panes"]) == 1
    assert out["afterCloseReload"]["ws"]["chatMode"] == "docked"
    assert out["afterCloseReload"]["paneCount"] == 1
    assert out["afterCloseReload"]["dvTabCount"] == 1
    assert out["afterCloseReload"]["groupCount"] == 1, out["afterCloseReload"]
    # 5. Narrow window (640x800) fits 4 panes cleanly without clipping past the viewport right edge.
    assert out["narrowFour"]["count"] == 4, out["narrowFour"]
    assert out["narrowFour"]["maxRight"] <= out["narrowFour"]["vw"] + 2, out["narrowFour"]
    assert out["narrowFour"]["minWidth"] >= 100, out["narrowFour"]


_PREVIEW_REUSE_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const BLANK_PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox", "--use-gl=angle", "--use-angle=swiftshader"],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  const errors = [];
  await page.route("https://tile.openstreetmap.org/**", (route) => route.fulfill({ status: 200, contentType: "image/png", body: BLANK_PNG }));
  page.on("pageerror", (e) => errors.push(e?.message || String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

  await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(
    () => window.__ready === true
      && window.__marquisSseReady === true
      && Boolean(document.querySelector('#chat-log .chat-preview-card[data-preview-table="metrics"] laceleaf-table[readonly] .tt-row'))
      && Boolean(document.querySelector('#chat-log .chat-preview-card[data-preview-table="photos"] laceleaf-gallery .laceleaf-gallery-img'))
      && document.querySelectorAll('#chat-log .chat-preview-card[data-preview-as="map"] laceleaf-map').length === 1
      && (document.querySelector('#chat-log .chat-preview-card[data-preview-as="map"] laceleaf-map .tm-meta')?.textContent || "").includes("mapped"),
    null,
    { timeout: 20000 },
  );
  await page.waitForTimeout(300);

  // 1 & 2. Preview grid readOnly contract + unified formatter (exact 0.00001 + citation object)
  const previewGrid = await page.evaluate(() => {
    const grid = document.querySelector('#chat-log .chat-preview-card[data-preview-table="metrics"] laceleaf-table[readonly]');
    const cells = [...grid.querySelectorAll(".tabulator-cell")].map((el) => el.textContent.trim());
    return {
      hasReadonlyAttr: grid.hasAttribute("readonly"),
      rowCount: grid.querySelectorAll(".tt-row").length,
      cells,
      rowOpen: grid.querySelectorAll(".row-open").length,
      thMenu: grid.querySelectorAll(".tabulator-header-popup-button, .th-menu").length,
      thSort: grid.querySelectorAll(".tabulator-col-sorter, .th-sort").length,
      ariaSelected: grid.querySelectorAll("[aria-selected]").length,
      rowTabindex: grid.querySelectorAll(".tt-row[tabindex]").length,
    };
  });

  // 2b. Snapshot semantics + explicit Refresh button: data_changed does NOT auto-refetch; clicking Refresh updates the card.
  let metricsRowsAfterDataChanged = 0;
  let metricsRowsOnRefresh = 0;
  let countingRefresh = false;
  const onMetricsReq = (r) => {
    if (!r.url().includes("/api/tables/metrics/rows")) return;
    if (countingRefresh) metricsRowsOnRefresh += 1;
    else metricsRowsAfterDataChanged += 1;
  };
  page.on("request", onMetricsReq);
  await page.evaluate(() => fetch("/api/tables/metrics", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      key: ["id"],
      rows: [{
        id: "m3",
        score: 9.5,
        source_ref: { file: "addendum.pdf", page: 7 },
        meta: { file: "", status: "new" },
        verified: true,
      }],
    }),
  }));
  await page.waitForTimeout(450);
  const snapshotBeforeRefresh = await page.evaluate(() => {
    const card = document.querySelector('#chat-log .chat-preview-card[data-preview-table="metrics"]');
    return {
      coverage: card?.querySelector(".chat-preview-coverage")?.textContent?.trim() || "",
      rowCount: card?.querySelectorAll("laceleaf-table[readonly] .tt-row").length || 0,
    };
  });
  countingRefresh = true;
  await page.locator('#chat-log .chat-preview-card[data-preview-table="metrics"] button[data-preview-action="refresh"]').click();
  await page.waitForFunction(
    () => document.querySelectorAll('#chat-log .chat-preview-card[data-preview-table="metrics"] laceleaf-table[readonly] .tt-row').length === 3
      && (document.querySelector('#chat-log .chat-preview-card[data-preview-table="metrics"] .chat-preview-coverage')?.textContent || "").includes("3 rows"),
    null,
    { timeout: 10000 },
  );
  page.off("request", onMetricsReq);
  const snapshotAfterRefresh = await page.evaluate(() => {
    const card = document.querySelector('#chat-log .chat-preview-card[data-preview-table="metrics"]');
    return {
      coverage: card?.querySelector(".chat-preview-coverage")?.textContent?.trim() || "",
      rowCount: card?.querySelectorAll("laceleaf-table[readonly] .tt-row").length || 0,
      hasM3: (card?.innerText || "").includes("m3"),
    };
  });

  // 3. Single live newest map in chat (6 map preview cards -> 1 live newest map + 5 "Show map" placeholders)
  const mapsBefore = await page.evaluate(() => {
    const cards = [...document.querySelectorAll('#chat-log .chat-preview-card[data-preview-as="map"]')];
    const live = [...document.querySelectorAll('#chat-log .chat-preview-card[data-preview-as="map"] laceleaf-map')];
    const placeholders = [...document.querySelectorAll('#chat-log .chat-preview-map-placeholder button')];
    const lastLive = live[live.length - 1];
    const lastLiveCard = lastLive?.closest(".chat-preview-card");
    const liveIdx = cards.findIndex((c) => Boolean(c.querySelector("laceleaf-map")));
    return {
      totalMapCards: cards.length,
      liveCount: live.length,
      placeholderCount: placeholders.length,
      liveIdx,
      placeholderLabels: [...new Set(placeholders.map((b) => b.textContent.trim()))],
      hasStage: Boolean(lastLive?.querySelector(".tm-stage")),
      stageHeight: Math.round(lastLive?.querySelector(".tm-stage")?.getBoundingClientRect().height || 0),
      unfilteredTmMeta: lastLive?.querySelector(".tm-meta")?.textContent?.trim() || "",
      unfilteredCoverage: lastLiveCard?.querySelector(".chat-preview-coverage")?.textContent?.trim() || "",
    };
  });

  // Clicking "Show map" on an older card swaps cleanly to 1 live map + 5 placeholders.
  await page.locator('#chat-log .chat-preview-map-placeholder button', { hasText: "Show map" }).first().click();
  await page.waitForTimeout(250);
  const mapsAfterSwap = await page.evaluate(() => {
    const cards = [...document.querySelectorAll('#chat-log .chat-preview-card[data-preview-as="map"]')];
    return {
      liveCount: document.querySelectorAll('#chat-log .chat-preview-card[data-preview-as="map"] laceleaf-map').length,
      placeholderCount: document.querySelectorAll('#chat-log .chat-preview-map-placeholder button').length,
      liveIdx: cards.findIndex((c) => Boolean(c.querySelector("laceleaf-map"))),
    };
  });

  // 4. Gallery preview card reuses <laceleaf-gallery> and prevents item-select selection
  const galleryCard = page.locator('#chat-log .chat-preview-card[data-preview-table="photos"]');
  const galleryBeforeClick = await page.evaluate(() => {
    const g = document.querySelector('#chat-log .chat-preview-card[data-preview-table="photos"] laceleaf-gallery');
    const imgs = [...g.querySelectorAll("img.laceleaf-gallery-img")].map((el) => el.getAttribute("src") || "");
    const foot = g.closest(".chat-preview-card")?.querySelector(".chat-preview-foot")?.textContent?.trim() || "";
    return {
      hasGallery: Boolean(g),
      itemCount: g.querySelectorAll(".laceleaf-gallery-item").length,
      imgs,
      foot,
    };
  });
  await galleryCard.locator("laceleaf-gallery .laceleaf-gallery-item").first().click();
  await page.waitForTimeout(100);
  const galleryAfterClick = await page.evaluate(() => {
    const g = document.querySelector('#chat-log .chat-preview-card[data-preview-table="photos"] laceleaf-gallery');
    return {
      selectedProp: g.selected,
      selectedTiles: g.querySelectorAll("[data-selected]").length,
      workspaceSelection: window.marquis.workspace().selection,
    };
  });

  // 1b. Open full Table pane for `metrics` and verify identical unified formatting in #records-table
  await page.locator('#chat-log .chat-preview-card[data-preview-table="metrics"] button', { hasText: "Open to side" }).click();
  await page.waitForSelector(".pane #records-table .tt-row", { timeout: 10000 });
  const fullTableCells = await page.evaluate(() =>
    [...document.querySelectorAll(".pane #records-table .tabulator-cell:not(.row-open-cell)")].map((el) => el.textContent.trim())
  );

  // 5. Filtered map preview (card 0, Iceland) renders only filtered points (no workaround footer) and opens the filtered Map pane.
  const firstMapCard = page.locator('#chat-log .chat-preview-card[data-preview-as="map"]').first();
  if (await firstMapCard.locator(".chat-preview-map-placeholder button").count()) {
    await firstMapCard.locator(".chat-preview-map-placeholder button").click();
  }
  await page.waitForFunction(
    () => {
      const card = document.querySelector('#chat-log .chat-preview-card[data-preview-as="map"]');
      return (card?.querySelector("laceleaf-map .tm-meta")?.textContent || "").includes("1 of 4 mapped")
        && (card?.querySelector(".chat-preview-coverage")?.textContent || "").includes("1 of 4 mapped");
    },
    null,
    { timeout: 15000 },
  );
  const filteredMapPreview = await page.evaluate(() => {
    const card = document.querySelector('#chat-log .chat-preview-card[data-preview-as="map"]');
    return {
      tmMeta: (card?.querySelector("laceleaf-map .tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
      headerCoverage: card?.querySelector(".chat-preview-coverage")?.textContent?.trim() || "",
      foot: card?.querySelector(".chat-preview-foot")?.innerText?.trim() || "",
      filteredTableActionCount: card?.querySelectorAll('button[data-preview-action="filtered-table"]').length || 0,
    };
  });
  await firstMapCard.locator('button[data-preview-action="side"]').click();
  await page.waitForFunction(
    () => window.marquis.workspace().panes.some((p) => p.table === "geo_sites" && p.as === "map" && p.filter?.filter?.includes("country:Iceland"))
      && (document.querySelector(".pane-body laceleaf-map .tm-meta")?.textContent || "").includes("1 of 4 mapped"),
    null,
    { timeout: 15000 },
  );
  const filteredMapPane = await page.evaluate(() => {
    const tm = document.querySelector(".pane-body laceleaf-map");
    return {
      tmMeta: (tm?.querySelector(".tm-meta")?.textContent || "").replace(/\s+/g, " ").trim(),
      query: tm?.getAttribute("query") || "",
      prefix: tm?.getAttribute("prefix") || "",
    };
  });

  console.log(JSON.stringify({
    errors,
    previewGrid,
    snapshotCheck: {
      metricsRowsAfterDataChanged,
      metricsRowsOnRefresh,
      before: snapshotBeforeRefresh,
      after: snapshotAfterRefresh,
    },
    fullTableCells,
    mapsBefore,
    mapsAfterSwap,
    galleryBeforeClick,
    galleryAfterClick,
    filteredMapPreview,
    filteredMapPane,
  }));
  await browser.close();
})().catch((e) => {
  console.log(JSON.stringify({ fatal: String(e?.stack || e) }));
  process.exit(1);
});
"""


def test_preview_cards_reuse_grid_map_gallery_and_unified_formatter(tmp_path: Path) -> None:
    from PIL import Image

    with ShellRuntime(tmp_path / "proj_reuse") as rt:
        # 1. Table with exact small float + citation struct + non-citation struct with empty file + boolean
        metrics_rel = rt.bucket.sql(
            """
            SELECT 'm1' AS id, 0.00001::DOUBLE AS score,
                   {'file': 'report.pdf', 'page': 4}::STRUCT(file VARCHAR, page INTEGER) AS source_ref,
                   {'file': '', 'status': 'missing'}::STRUCT(file VARCHAR, status VARCHAR) AS meta,
                   FALSE AS verified
            UNION ALL
            SELECT 'm2' AS id, 1.25::DOUBLE AS score,
                   {'file': 'memo.pdf', 'page': 2}::STRUCT(file VARCHAR, page INTEGER) AS source_ref,
                   {'file': '', 'status': 'ok'}::STRUCT(file VARCHAR, status VARCHAR) AS meta,
                   TRUE AS verified
            """
        )
        rt.bucket.add_table("metrics", metrics_rel, key="id")

        # 2. Gallery table with 6 real image rows (5 shown + 1 more)
        img_paths: dict[str, Path] = {}
        for i, colour in enumerate(("red", "green", "blue", "yellow", "purple", "orange"), start=1):
            p = tmp_path / f"img_{i}.png"
            Image.new("RGB", (48, 36), colour).save(p)
            img_paths[f"img_{i}.png"] = p
        rt.bucket.add_files("files", img_paths)
        file_refs = {r["file"]: r["unit_ref"] for r in rt.bucket["files"].rows()}
        rt.bucket.add_table(
            "photos",
            [{"id": f"p{i}", "file_ref": file_refs[f"img_{i}.png"], "caption": f"Photo {i}"} for i in range(1, 7)],
            key="id",
        )
        rt.bucket.set_bindings(
            "photos",
            {
                "img": {"kind": "image", "column": "file_ref"},
                "txt": {"kind": "text", "column": "caption"},
            },
        )

        # 3. Geo table for map previews
        rt.bucket.add_table(
            "geo_sites",
            [
                {"country": country, "capital": capital, "location": laceleaf.Point(lat, lon)}
                for country, capital, lat, lon in _CAPITALS[:4]
            ],
            key="country",
            types={"location": laceleaf.Point},
        )
        rt.bucket.set_bindings("geo_sites", {"geo": {"kind": "geo", "column": "location"}})

        # Turn 1: table + gallery + first map; Turns 2..6: 5 more maps (6 total -> tests <= 4 WebGL cap)
        t1 = rt.store.create_turn("Show metrics, photos, and map")
        for pane in (
            {"kind": "table", "table": "metrics", "as": "table"},
            {"kind": "table", "table": "photos", "as": "gallery"},
            {"kind": "table", "table": "geo_sites", "as": "map", "filter": {"filter": ["country:Iceland"]}},
        ):
            rt.store.append_event(t1["id"], "preview", {"pane": pane, **pane})
        rt.complete_turn(t1["id"], "Here are the metrics, photos, and map.")

        for n in range(2, 7):
            tn = rt.store.create_turn(f"Show map turn {n}")
            mp = {"kind": "table", "table": "geo_sites", "as": "map"}
            rt.store.append_event(tn["id"], "preview", {"pane": mp, **mp})
            rt.complete_turn(tn["id"], f"Map {n}.")

        with ShellServer(rt) as srv:
            out = _run_pw(_PREVIEW_REUSE_JS, {"url": srv.url}, timeout=120)

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == [], out["errors"]

    # 1. Unified formatter matches in both preview grid and full #records-table
    pg = out["previewGrid"]
    assert pg["hasReadonlyAttr"] is True and pg["rowCount"] == 2, pg
    assert "0.00001" in pg["cells"] and "0" not in pg["cells"], pg["cells"]
    assert "report.pdf p.4" in pg["cells"], pg["cells"]
    assert '{"file":"","status":"missing"}' in pg["cells"], pg["cells"]
    assert all("[object Object]" not in c for c in pg["cells"]), pg["cells"]
    assert "0.00001" in out["fullTableCells"], out["fullTableCells"]
    assert "report.pdf p.4" in out["fullTableCells"], out["fullTableCells"]
    assert '{"file":"","status":"missing"}' in out["fullTableCells"], out["fullTableCells"]
    assert all("[object Object]" not in c for c in out["fullTableCells"]), out["fullTableCells"]

    # 2. Read-only preview grid omits interactive chrome and focus/selection attributes
    assert pg["rowOpen"] == 0, pg
    assert pg["thMenu"] == 0, pg
    assert pg["thSort"] == 0, pg
    assert pg["ariaSelected"] == 0, pg
    assert pg["rowTabindex"] == 0, pg

    # 2b. Snapshot semantics + Refresh button: data_changed does not auto-refetch; Refresh updates the card
    sc = out["snapshotCheck"]
    assert sc["metricsRowsAfterDataChanged"] == 0, sc
    assert sc["before"] == {"coverage": "2 rows", "rowCount": 2}, sc
    assert sc["metricsRowsOnRefresh"] == 1, sc
    assert sc["after"] == {"coverage": "3 rows", "rowCount": 3, "hasM3": True}, sc

    # 3. Single live newest map in chat (6 map cards -> 1 live newest + 5 "Show map" placeholders)
    mb = out["mapsBefore"]
    assert mb["totalMapCards"] == 6, mb
    assert mb["liveCount"] == 1, mb
    assert mb["placeholderCount"] == 5, mb
    assert mb["liveIdx"] == 5, mb
    assert mb["placeholderLabels"] == ["Show map"], mb
    assert mb["hasStage"] is True and mb["stageHeight"] >= 150, mb
    assert "4 mapped" in mb["unfilteredTmMeta"] and "of" not in mb["unfilteredTmMeta"], mb
    assert "4 mapped" in mb["unfilteredCoverage"] and "of" not in mb["unfilteredCoverage"], mb
    assert out["mapsAfterSwap"] == {"liveCount": 1, "placeholderCount": 5, "liveIdx": 0}, out["mapsAfterSwap"]

    # 4. Gallery preview uses real <laceleaf-gallery> and blocks item-select selection
    gb = out["galleryBeforeClick"]
    assert gb["hasGallery"] is True and gb["itemCount"] == 5, gb
    assert len(gb["imgs"]) == 5 and all(src.startswith("/laceleaf/file/") for src in gb["imgs"]), gb
    assert "+ 1 more item" in gb["foot"], gb
    ga = out["galleryAfterClick"]
    assert ga["selectedProp"] is None and ga["selectedTiles"] == 0, ga
    assert ga["workspaceSelection"] is None, ga

    # 5. Filtered map preview shows filtered counts directly (no workaround footer) and opens the filtered Map pane
    fmp = out["filteredMapPreview"]
    assert "1 of 4 mapped" in fmp["tmMeta"], fmp
    assert "1 of 4 mapped" in fmp["headerCoverage"], fmp
    assert fmp["foot"] == "", fmp
    assert fmp["filteredTableActionCount"] == 0, fmp
    assert "1 of 4 mapped" in out["filteredMapPane"]["tmMeta"], out["filteredMapPane"]
    assert out["filteredMapPane"]["prefix"] == "/api", out["filteredMapPane"]
    assert "country" in out["filteredMapPane"]["query"] and "Iceland" in out["filteredMapPane"]["query"], out["filteredMapPane"]


_BOOKMARK_PARITY_JS = r"""
const { chromium } = require(process.env.PW_CORE_DIR);
const cfg = JSON.parse(process.env.PW_CFG);
const BLANK_PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PW_CHROMIUM_BIN,
    headless: true,
    args: ["--no-sandbox", "--use-gl=angle", "--use-angle=swiftshader"],
  });
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1520, height: 900 } });
    await page.route("https://tile.openstreetmap.org/**", (route) =>
      route.fulfill({ status: 200, contentType: "image/png", body: BLANK_PNG }),
    );
    page.on("pageerror", (e) => errors.push(e?.message || String(e)));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

    await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__ready === true && window.__marquisSseReady === true, null, { timeout: 15000 });
    await page.waitForFunction(() => document.querySelectorAll("#chat-log .chat-preview-card").length === 2, null, { timeout: 15000 });

    // 1. Blocker #2: omitted `as` on a table card with geo bindings bookmarks and opens as `as: "table"`, not `"map"`.
    const sitesCard = page.locator('#chat-log .chat-preview-card[data-preview-table="sites"]');
    const sitesCardAs = await sitesCard.getAttribute("data-preview-as");
    await sitesCard.hover();
    await sitesCard.locator(".bookmark-btn").click();
    await page.waitForFunction(
      () => document.querySelector('#chat-log .chat-preview-card[data-preview-table="sites"] .bookmark-btn')?.getAttribute("aria-pressed") === "true",
      null,
      { timeout: 10000 },
    );
    const bookmarksAfterSites = await page.evaluate(async () => (await fetch("/api/bookmarks").then((r) => r.json())).bookmarks);
    await sitesCard.locator('button[data-preview-action="side"]').click();
    await page.waitForFunction(
      () => window.marquis.workspace().panes.length === 1 && document.querySelector(".pane #records-table .tt-row"),
      null,
      { timeout: 10000 },
    );
    const sitesPane = await page.evaluate(() => ({
      spec: window.marquis.workspace().panes[0],
      pressed: document.querySelector(".pane .pane-head .bookmark-btn")?.getAttribute("aria-pressed"),
    }));

    // 2. Blocker #3: gallery card bookmark matches opened gallery pane (default overlays omitted), focuses existing, and unfills when overlay toggled.
    const framesCard = page.locator('#chat-log .chat-preview-card[data-preview-table="frames"]');
    await framesCard.hover();
    await framesCard.locator(".bookmark-btn").click();
    await page.waitForFunction(
      () => document.querySelector('#chat-log .chat-preview-card[data-preview-table="frames"] .bookmark-btn')?.getAttribute("aria-pressed") === "true",
      null,
      { timeout: 10000 },
    );
    await framesCard.locator('button[data-preview-action="side"]').click();
    await page.waitForFunction(
      () => window.marquis.workspace().panes.length === 2 && Boolean(document.querySelector(".pane laceleaf-gallery .laceleaf-gallery-item")),
      null,
      { timeout: 10000 },
    );
    const galleryOpened = await page.evaluate(() => {
      const panes = window.marquis.workspace().panes;
      const gPane = panes.find((p) => p.table === "frames");
      const heads = [...document.querySelectorAll(".pane .pane-head")];
      const gHead = heads.find((h) => h.querySelector("h2")?.textContent?.trim() === "frames");
      return {
        paneCount: panes.length,
        spec: gPane,
        pressed: gHead?.querySelector(".bookmark-btn")?.getAttribute("aria-pressed"),
      };
    });
    // Clicking the frames gallery bookmark in sidebar focuses the existing gallery pane instead of adding a 3rd pane.
    await page.locator('#shell-sidebar [data-section="bookmarks"] .sidebar-bookmark-row .sidebar-item-btn', { hasText: "frames gallery" }).click();
    await page.waitForTimeout(150);
    const galleryCountAfterSidebarClick = await page.evaluate(() => window.marquis.workspace().panes.length);
    // Unchecking the default `faces` overlay unfills the gallery pane's bookmark button.
    await page.locator(".pane .pane-head input[type='checkbox']").uncheck();
    await page.waitForFunction(
      () => {
        const gHead = [...document.querySelectorAll(".pane .pane-head")].find((h) => h.querySelector("h2")?.textContent?.trim() === "frames");
        const gPane = window.marquis.workspace().panes.find((p) => p.table === "frames");
        return gHead?.querySelector(".bookmark-btn")?.getAttribute("aria-pressed") === "false"
          && Array.isArray(gPane?.overlays) && gPane.overlays.length === 0;
      },
      null,
      { timeout: 10000 },
    );
    const galleryAfterUncheck = await page.evaluate(() => window.marquis.workspace().panes.find((p) => p.table === "frames"));

    // 3. Blocker #1: changing a bookmarked search pane's query via global search unfills its bookmark icon and updates tabbar/sidebar.
    await page.fill("#global-search-input", "Reykjavik");
    await page.press("#global-search-input", "Enter");
    await page.waitForFunction(
      () => window.marquis.workspace().panes.some((p) => p.kind === "search" && p.q === "Reykjavik"),
      null,
      { timeout: 10000 },
    );
    await page.locator(".pane").filter({ has: page.locator(".pane-head h2", { hasText: "Search" }) }).locator(".pane-head .bookmark-btn").click();
    await page.waitForFunction(
      () => {
        const sHead = [...document.querySelectorAll(".pane .pane-head")].find((h) => h.querySelector("h2")?.textContent?.trim() === "Search");
        const bmBtn = [...document.querySelectorAll('#shell-sidebar [data-section="bookmarks"] .sidebar-bookmark-row .sidebar-item-btn')]
          .find((b) => b.textContent.includes("search: Reykjavik"));
        return sHead?.querySelector(".bookmark-btn")?.getAttribute("aria-pressed") === "true"
          && bmBtn?.getAttribute("aria-current") === "true";
      },
      null,
      { timeout: 10000 },
    );
    await page.fill("#global-search-input", "Oslo");
    await page.press("#global-search-input", "Enter");
    await page.waitForFunction(
      () => {
        const sHead = [...document.querySelectorAll(".pane .pane-head")].find((h) => h.querySelector("h2")?.textContent?.trim() === "Search");
        const tabLabels = [...document.querySelectorAll("#shell-tabbar .shell-tab-label")].map((el) => el.textContent.trim());
        const bmBtn = [...document.querySelectorAll('#shell-sidebar [data-section="bookmarks"] .sidebar-bookmark-row .sidebar-item-btn')]
          .find((b) => b.textContent.includes("search: Reykjavik"));
        return sHead?.querySelector(".bookmark-btn")?.getAttribute("aria-pressed") === "false"
          && tabLabels.includes("Search: Oslo")
          && bmBtn?.getAttribute("aria-current") === "false";
      },
      null,
      { timeout: 10000 },
    );
    const searchAfterChange = await page.evaluate(() => {
      const sHead = [...document.querySelectorAll(".pane .pane-head")].find((h) => h.querySelector("h2")?.textContent?.trim() === "Search");
      const bmBtn = [...document.querySelectorAll('#shell-sidebar [data-section="bookmarks"] .sidebar-bookmark-row .sidebar-item-btn')]
        .find((b) => b.textContent.includes("search: Reykjavik"));
      return {
        pressed: sHead?.querySelector(".bookmark-btn")?.getAttribute("aria-pressed"),
        tabLabels: [...document.querySelectorAll("#shell-tabbar .shell-tab-label")].map((el) => el.textContent.trim()),
        sidebarCurrent: bmBtn?.getAttribute("aria-current"),
        searchSpec: window.marquis.workspace().panes.find((p) => p.kind === "search"),
      };
    });

    console.log(JSON.stringify({
      errors,
      sitesCardAs,
      bookmarksAfterSites,
      sitesPane,
      galleryOpened,
      galleryCountAfterSidebarClick,
      galleryAfterUncheck,
      searchAfterChange,
    }));
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.log(JSON.stringify({ fatal: String(e?.stack || e) }));
  process.exit(1);
});
"""


def test_bookmark_parity_for_search_omitted_as_and_gallery_overlays(tmp_path: Path) -> None:
    from PIL import Image

    with ShellRuntime(tmp_path / "proj_bm_parity") as rt:
        rt.bucket.add_table(
            "sites",
            [{"id": "s1", "name": "Reykjavik", "location": laceleaf.Point(64.1466, -21.9426)}],
            key="id",
            types={"location": laceleaf.Point},
        )
        rt.bucket.set_bindings("sites", {"geo": {"kind": "geo", "column": "location"}})

        img_path = tmp_path / "frame1.png"
        Image.new("RGB", (64, 48), "teal").save(img_path)
        rt.bucket.add_files("files", {"frame1.png": img_path})
        file_ref = rt.bucket["files"].project("unit_ref").fetchone()[0]
        rt.bucket.add_table("frames", [{"id": "fr1", "img": file_ref}], key="id")
        rt.bucket.set_bindings("frames", {"img": {"kind": "image", "column": "img"}})
        rt.bucket.add_table(
            "faces",
            [{"id": "fc1", "frame_id": "fr1", "x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5}],
            key="id",
        )
        rt.bucket.set_bindings(
            "faces",
            {"box": {"kind": "box", "columns": ["x0", "y0", "x1", "y1"], "ref": "frame_id", "to": "frames.id"}},
        )

        turn = rt.store.create_turn("Show sites and frames")
        for pane in (
            {"kind": "table", "table": "sites"},  # intentionally omits `as`
            {"kind": "table", "table": "frames", "as": "gallery"},
        ):
            rt.store.append_event(turn["id"], "preview", {"pane": pane})
        rt.complete_turn(turn["id"], "Here are the sites table and frames gallery.")

        with ShellServer(rt) as srv:
            out = _run_pw(_BOOKMARK_PARITY_JS, {"url": srv.url}, timeout=90)

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == [], out["errors"]
    assert out["sitesCardAs"] == "table"
    assert len(out["bookmarksAfterSites"]) == 1
    assert out["bookmarksAfterSites"][0]["spec"] == {"kind": "table", "table": "sites", "as": "table"}
    assert out["sitesPane"] == {"spec": {"kind": "table", "table": "sites", "as": "table"}, "pressed": "true"}
    assert out["galleryOpened"] == {
        "paneCount": 2,
        "spec": {"kind": "table", "table": "frames", "as": "gallery"},
        "pressed": "true",
    }
    assert out["galleryCountAfterSidebarClick"] == 2
    assert out["galleryAfterUncheck"] == {"kind": "table", "table": "frames", "as": "gallery", "overlays": []}
    assert out["searchAfterChange"]["pressed"] == "false"
    assert "Search: Oslo" in out["searchAfterChange"]["tabLabels"]
    assert out["searchAfterChange"]["sidebarCurrent"] == "false"
    assert out["searchAfterChange"]["searchSpec"] == {"kind": "search", "q": "Oslo"}


_PER_CARD_AND_BOOKMARK_ISOLATION_JS = _PREVIEW_ISOLATION_JS.split('  await page.route("**/api/**"')[0] + r"""
  let holdBmGet = false, releaseBmGet = null;
  let holdBmPost = false, releaseBmPost = null;
  let notesRowsCount = 0;

  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.includes("events")) return route.continue();
    if (!proxyToB && url.pathname === "/api/bookmarks" && route.request().method() === "GET" && holdBmGet) {
      const resp = await route.fetch();
      await new Promise((resolve) => { releaseBmGet = resolve; });
      return route.fulfill({ response: resp });
    }
    if (!proxyToB && url.pathname === "/api/bookmarks" && route.request().method() === "POST" && holdBmPost) {
      await new Promise((resolve) => { releaseBmPost = resolve; });
      return route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "stale ProjectA boom" }) });
    }
    if (!proxyToB && url.pathname === "/api/tables/notes/rows") notesRowsCount++;
    const resp = await route.fetch(proxyToB ? { url: cfg.other + url.pathname + url.search } : {});
    return route.fulfill({ response: resp });
  });

  await page.goto(cfg.url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(
    () => window.__ready === true && window.__marquisSseReady === true
      && document.querySelector("#chat-log .chat-preview-card")?.innerText.includes("3 rows"),
    null,
    { timeout: 15000 },
  );
  const emit = (name, data) => page.evaluate(
    ([n, d]) => window.__lastEs.dispatchEvent(new MessageEvent(n, { data: JSON.stringify(d) })),
    [name, data],
  );
  const addRow = (row) => page.evaluate(async (r) => {
    const res = await fetch("/api/tables/notes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rows: [r] }),
    });
    if (!res.ok) throw new Error("addRow failed: " + res.status);
  }, row);

  // 1. Add 4th row, then emit a second turn asking for the same table -> card 2 shows 4 rows while card 1 stays at 3.
  await addRow({ id: 4, body: "RowFour" });
  await emit("turn_updated", {
    id: "turn-second",
    seq: 99,
    status: "done",
    prompt: "Show notes again",
    previews: [{ title: "Notes again", pane: { kind: "table", table: "notes", as: "table" } }],
  });
  await page.waitForFunction(
    () => {
      const cards = [...document.querySelectorAll("#chat-log .chat-preview-card")];
      return cards.length === 2 && cards.some((c) => c.innerText.includes("4 rows"));
    },
    null,
    { timeout: 10000 },
  );
  const cardTexts = () => page.evaluate(() => [...document.querySelectorAll("#chat-log .chat-preview-card")].map((c) => ({
    cov: c.querySelector(".chat-preview-coverage")?.textContent?.trim() || "",
    text: c.innerText,
  })));
  const afterSecondTurn = await cardTexts();
  const readsAfterSecondTurn = notesRowsCount;

  // 2. Add 5th row and Refresh only the newer (4-row) card -> it updates to 5 rows while the older card stays at 3 rows.
  await addRow({ id: 5, body: "RowFive" });
  const secondCardIdx = afterSecondTurn.findIndex((c) => c.cov === "4 rows");
  await page.locator("#chat-log .chat-preview-card").nth(secondCardIdx).locator('button[data-preview-action="refresh"]').click();
  await page.waitForFunction(
    (idx) => document.querySelectorAll("#chat-log .chat-preview-card")[idx]?.querySelector(".chat-preview-coverage")?.textContent?.trim() === "5 rows",
    secondCardIdx,
    { timeout: 10000 },
  );
  const afterRefreshSecond = await cardTexts();

  // 3. Delayed Project A GET + failing POST /api/bookmarks must not overwrite Project B or show stale error after live project switch.
  holdBmGet = true;
  holdBmPost = true;
  await emit("data_changed", { reason: "bookmarks" });
  await page.locator("#chat-log .chat-preview-card").nth(secondCardIdx).hover();
  await page.locator("#chat-log .chat-preview-card").nth(secondCardIdx).locator(".bookmark-btn").click();
  for (let i = 0; i < 40 && (!releaseBmGet || !releaseBmPost); i++) await page.waitForTimeout(50);

  proxyToB = true;
  await emit("ready", {});
  await page.waitForFunction(
    () => document.querySelector('#shell-sidebar [data-section="bookmarks"] .sidebar-bookmark-row')?.textContent?.includes("ProjectB"),
    null,
    { timeout: 10000 },
  );
  const bmsBeforeRelease = await page.evaluate(() => [...document.querySelectorAll('#shell-sidebar [data-section="bookmarks"] .sidebar-item-name')].map((n) => n.textContent.trim()));
  releaseBmGet();
  releaseBmPost();
  await page.waitForTimeout(400);
  const bmsAfterRelease = await page.evaluate(() => [...document.querySelectorAll('#shell-sidebar [data-section="bookmarks"] .sidebar-item-name')].map((n) => n.textContent.trim()));
  const noticeAfterRelease = await page.evaluate(() => document.querySelector("#shell-notice")?.textContent?.trim() || "");

  console.log(JSON.stringify({
    afterSecondTurn,
    readsAfterSecondTurn,
    afterRefreshSecond,
    secondCardIdx,
    bmsBeforeRelease,
    bmsAfterRelease,
    noticeAfterRelease,
    errors,
  }));
  await browser.close();
})().catch((err) => {
  console.log(JSON.stringify({ fatal: String(err && err.stack || err) }));
  process.exit(1);
});
"""


def test_per_card_snapshot_independence_and_bookmark_project_isolation(tmp_path: Path):
    """Per-card cache keys isolate snapshots/Refresh across turns, and live project switch ignores stale bookmark replies."""
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    pane = {"kind": "table", "table": "notes", "as": "table"}
    with ShellRuntime(proj_a) as rt_a, ShellRuntime(proj_b) as rt_b:
        rt_a.bucket.add_table(
            "notes",
            [{"id": 1, "body": "RowOne"}, {"id": 2, "body": "RowTwo"}, {"id": 3, "body": "RowThree"}],
            key="id",
        )
        rt_a.store.save_bookmark("ProjectA", {"kind": "search", "q": "alpha"})
        turn_a = rt_a.store.create_turn("Show notes")
        rt_a.store.append_event(turn_a["id"], "preview", {"title": "Notes", "pane": pane})
        rt_a.complete_turn(turn_a["id"], "Showing 3 notes.")

        rt_b.bucket.add_table("notes", [{"id": 1, "body": "ProjectBNote"}], key="id")
        rt_b.store.save_bookmark("ProjectB", pane)
        turn_b = rt_b.store.create_turn("Show Project B")
        rt_b.store.append_event(turn_b["id"], "preview", {"title": "Notes B", "pane": pane})
        rt_b.complete_turn(turn_b["id"], "Showing B.")

        with ShellServer(rt_a) as srv_a, ShellServer(rt_b) as srv_b:
            out = _run_pw(
                _PER_CARD_AND_BOOKMARK_ISOLATION_JS,
                {"url": srv_a.url, "other": srv_b.url.rstrip("/")},
                timeout=90,
            )

    assert "fatal" not in out, out.get("fatal")
    assert out["errors"] == [], out["errors"]
    assert out["readsAfterSecondTurn"] == 2
    covs_second = [c["cov"] for c in out["afterSecondTurn"]]
    assert sorted(covs_second) == ["3 rows", "4 rows"], out["afterSecondTurn"]
    old_idx = 1 - out["secondCardIdx"]
    assert "RowFour" not in out["afterSecondTurn"][old_idx]["text"]
    assert "RowFour" in out["afterSecondTurn"][out["secondCardIdx"]]["text"]
    assert out["afterRefreshSecond"][old_idx]["cov"] == "3 rows"
    assert out["afterRefreshSecond"][out["secondCardIdx"]]["cov"] == "5 rows"
    assert out["bmsBeforeRelease"] == ["ProjectB"]
    assert out["bmsAfterRelease"] == ["ProjectB"]
    assert "stale ProjectA boom" not in out["noticeAfterRelease"]
