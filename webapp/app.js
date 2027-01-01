(() => {
  "use strict";

  const tg = window.Telegram?.WebApp;
  const screen = document.getElementById("screen");
  const connection = document.getElementById("connection-label");
  const connectionBox = document.querySelector(".connection");
  const toastBox = document.getElementById("toast");
  const state = { user: null, modes: {}, room: null, view: "games", timer: null, draft: [], mineFlagMode: false };
  const glyphs = { normal: "۰۱", blitz: "۰۲", stealth: "۰۳", wordle: "۰۴", memory: "۰۵", reaction: "۰۶", spy: "۰۷", minesweeper: "۰۸" };
  const accents = { normal: "#55f7ff", blitz: "#ffc45a", stealth: "#a994ff", wordle: "#c8ff63", memory: "#7cf0a4", reaction: "#ff9b5a", spy: "#ff51d5", minesweeper: "#e59a64" };

  tg?.ready();
  tg?.expand();
  if (tg?.requestFullscreen) {
    try { tg.requestFullscreen()?.catch?.(() => {}); } catch { /* Full-screen can be unavailable in older Telegram clients. */ }
  }
  function syncTelegramTheme() {
    const light = !tg || tg.colorScheme === "light";
    document.documentElement.dataset.theme = light ? "light" : "dark";
    const header = light ? "#f4f0e7" : "#151b19";
    tg?.setHeaderColor?.(header);
    tg?.setBackgroundColor?.(header);
    tg?.setBottomBarColor?.(header);
  }
  syncTelegramTheme();
  tg?.onEvent?.("themeChanged", syncTelegramTheme);

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function button(text, cls, onClick, disabled = false) {
    const node = el("button", `button ${cls || ""}`, text);
    node.type = "button";
    node.disabled = Boolean(disabled);
    node.addEventListener("click", onClick);
    return node;
  }
  function toast(message) {
    toastBox.textContent = message;
    toastBox.classList.add("show");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => toastBox.classList.remove("show"), 2600);
    tg?.HapticFeedback?.notificationOccurred?.("error");
  }
  function haptic(kind = "light") { tg?.HapticFeedback?.impactOccurred?.(kind); }
  function fa(value) { return String(value).replace(/[0-9]/g, digit => "۰۱۲۳۴۵۶۷۸۹"[Number(digit)]); }
  function setOnline(online) {
    connection.textContent = online ? "اتصال پایدار" : "اتصال قطع شد";
    connectionBox.classList.toggle("offline", !online);
  }
  function authHeaders() {
    return { "Authorization": `tma ${tg?.initData || ""}`, "Content-Type": "application/json" };
  }
  async function api(path, options = {}) {
    const response = await fetch(path, {
      method: options.method || "GET",
      headers: authHeaders(),
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      cache: "no-store",
    });
    const raw = await response.text();
    let data;
    try { data = raw ? JSON.parse(raw) : {}; }
    catch { data = { message: raw }; }
    if (response.status === 403 && data?.error === "channel_required") {
      showChannelGate(data);
      const err = new Error(data.message || "عضویت در کانال لازم است.");
      err.gate = true;
      throw err;
    }
    if (!response.ok) {
      const message = data.message || data.error || "ارتباط با سرور ناموفق بود.";
      throw new Error(message);
    }
    setOnline(true);
    return data;
  }
  function clearScreen() { screen.replaceChildren(); }
  function sectionTitle(title, code) {
    const row = el("div", "section-heading");
    row.append(el("h2", "", title), el("span", "", code));
    return row;
  }
  function showChannelGate(data) {
    stopPolling();
    clearScreen();
    const panel = el("section", "panel");
    panel.append(el("div", "micro-label", "عضویت در کانال"), el("h2", "", "ورود به بازی‌ها"),
      el("p", "muted", data.message || "برای ادامه باید عضو کانال شوی."));
    const actions = el("div", "button-row");
    if (data.join_url) actions.append(button("عضویت در کانال", "primary", () => openTelegramLink(data.join_url)));
    actions.append(button("بررسی دوباره", "", () => bootstrap(true)));
    panel.append(actions);
    screen.append(panel);
  }
  function openTelegramLink(url) {
    if (tg?.openTelegramLink) tg.openTelegramLink(url);
    else window.open(url, "_blank", "noopener,noreferrer");
  }
  function renderHome() {
    stopPolling();
    state.room = null;
    state.mineFlagMode = false;
    state.view = "games";
    clearScreen();
    const hero = el("section", "hero");
    const content = el("div", "hero-content");
    content.append(el("div", "eyebrow", "آماده‌ای؟ · بازی از همین‌جا شروع می‌شود"));
    const title = el("h1");
    title.append(document.createTextNode("بازی شروع می‌شود، "));
    title.append(el("span", "", "همین‌جا"));
    content.append(title, el("p", "", "مودت را انتخاب کن، اتاق بساز و لینک اختصاصی را برای گروه بفرست."),
      el("div", "hero-chip", "بازی‌های کوتاه · جمع‌های دوستانه · رقابت زنده"));
    hero.append(content);
    screen.append(hero, sectionTitle("بازی را انتخاب کن", `${fa(Object.keys(state.modes).length)} بازی`));
    const grid = el("section", "mode-grid");
    Object.entries(state.modes).forEach(([key, info]) => {
      const card = el("button", `mode-card ${key === "spy" ? "spy-feature" : ""}`);
      card.type = "button";
      card.style.setProperty("--accent", accents[key] || "#55f7ff");
      card.append(el("div", "mode-code", glyphs[key] || "##"), el("h3", "", info.name), el("p", "", info.sub),
        el("span", "mode-players", info.players));
      if (key === "spy") card.append(el("span", "spy-seal", "؟"));
      card.addEventListener("click", () => openMode(key));
      grid.append(card);
    });
    screen.append(grid);
    setDock("games");
  }
  function openMode(key) {
    const info = state.modes[key];
    if (!info) return;
    haptic();
    clearScreen();
    const panel = el("section", "panel");
    const head = el("div", "panel-title");
    head.append(el("h2", "", info.name), el("span", "micro-label", "تنظیم بازی"));
    panel.append(head, el("p", "muted", info.sub));
    const label = el("label", "field-label", "ظرفیت اتاق");
    const select = document.createElement("select");
    select.className = "field";
    select.dataset.focusKey = "max-players";
    const minPlayers = key === "spy" ? 3 : key === "minesweeper" ? 1 : 2;
    for (let count = minPlayers; count <= 6; count++) {
      const option = document.createElement("option");
      option.value = String(count);
      option.textContent = `${fa(count)} بازیکن`;
      if (count === 6) option.selected = true;
      select.append(option);
    }
    panel.append(label, select);
    let rounds = 10, wordLength = 5, difficulty = "easy";
    if (["normal", "blitz", "stealth", "wordle"].includes(key)) {
      const roundLabel = el("label", "field-label", "تعداد دورها");
      const roundSelect = document.createElement("select"); roundSelect.className = "field"; roundSelect.dataset.focusKey = "round-count";
      for (let count = 3; count <= 10; count++) {
        const option = document.createElement("option"); option.value = String(count); option.textContent = `${fa(count)} دور`;
        if (count === 10) option.selected = true;
        roundSelect.append(option);
      }
      roundSelect.addEventListener("change", () => { rounds = Number(roundSelect.value); });
      panel.append(roundLabel, roundSelect);
    }
    if (key === "wordle") {
      const lengthLabel = el("label", "field-label", "طول واژه");
      const lengthSelect = document.createElement("select"); lengthSelect.className = "field"; lengthSelect.dataset.focusKey = "word-length";
      for (const length of [4, 5, 6, 7]) {
        const option = document.createElement("option"); option.value = String(length); option.textContent = `${fa(length)} حرف`;
        if (length === 5) option.selected = true;
        lengthSelect.append(option);
      }
      lengthSelect.addEventListener("change", () => { wordLength = Number(lengthSelect.value); });
      const difficultyLabel = el("label", "field-label", "درجه‌ی دشواری");
      const difficultySelect = document.createElement("select"); difficultySelect.className = "field"; difficultySelect.dataset.focusKey = "difficulty";
      [["easy", "آسان"], ["medium", "معمولی"], ["hard", "سخت"]].forEach(([value, name]) => {
        const option = document.createElement("option"); option.value = value; option.textContent = name; difficultySelect.append(option);
      });
      difficultySelect.addEventListener("change", () => { difficulty = difficultySelect.value; });
      panel.append(lengthLabel, lengthSelect, difficultyLabel, difficultySelect);
    }
    panel.append(el("p", "muted", key === "spy"
      ? "دو دقیقه گفت‌وگو، پرسش و پاسخ، سپس رأی‌گیری. اگر سازنده نباشد رأی‌گیری خودکار شروع می‌شود."
      : key === "minesweeper"
        ? "صفحه‌ی ۸×۸ با ۱۰ مین. اولین خانه امن است؛ می‌توانی تکی یا در رقابت با گروه بازی کنی."
        : "اتاق خصوصی با کد امن ساخته می‌شود. بازیکنان با پیوند اختصاصی وارد می‌شوند."));
    const actions = el("div", "button-row");
    actions.append(button("ساخت اتاق", "primary", async () => {
      try {
        const room = await api("/api/rooms", { method: "POST", body: { mode: key, max_players: Number(select.value), rounds, word_length: wordLength, difficulty } });
        state.room = room;
        setRoomUrl(room.room_id);
        renderRoom(room);
      } catch (error) { if (!error.gate) toast(error.message); }
    }));
    actions.append(button("بازگشت", "ghost", renderHome));
    panel.append(actions);
    screen.append(panel);
  }
  function setRoomUrl(roomId) {
    const url = new URL(window.location.href);
    url.searchParams.set("room", roomId);
    history.replaceState({}, "", url);
  }
  function clearRoomUrl() {
    const url = new URL(window.location.href);
    url.searchParams.delete("room");
    history.replaceState({}, "", url);
  }
  function setDock(active) {
    document.querySelectorAll(".dock-item").forEach(item => item.classList.toggle("active", item.dataset.view === active));
  }
  async function openRoomByCode(code) {
    const normalized = String(code || "").trim().toUpperCase();
    if (!/^[0-9A-F]{16}$/.test(normalized)) { toast("کد اتاق باید ۱۶ نویسه باشد."); return; }
    try {
      const room = await api(`/api/rooms/${normalized}/join`, { method: "POST", body: {} });
      state.room = room;
      setRoomUrl(room.room_id);
      renderRoom(room);
    } catch (error) { if (!error.gate) toast(error.message); }
  }
  async function refreshRoom() {
    if (!state.room) return;
    try {
      const room = await api(`/api/rooms/${state.room.room_id}`);
      if (!state.room || state.room.room_id !== room.room_id) return;
      state.room = room;
      if (state.view === "room") renderRoom(room, true);
    } catch (error) {
      setOnline(false);
      if (error.gate) return;
    }
  }
  function startPolling() {
    stopPolling();
    state.timer = setInterval(refreshRoom, 1800);
  }
  function stopPolling() { if (state.timer) clearInterval(state.timer); state.timer = null; }
  function renderRoom(room, preserveInput = false) {
    state.view = "room";
    setDock("room");
    const focus = preserveInput ? document.activeElement : null;
    const focusKey = focus?.dataset?.focusKey;
    const focusValue = focus && "value" in focus ? focus.value : null;
    clearScreen();
    const panel = el("section", "panel");
    const head = el("div", "panel-title");
    let status = room.status === "lobby" ? "در انتظار" : room.status === "playing" ? "در حال بازی" : "پایان";
    const timerDeadline = room.mode === "memory" && room.state?.phase === "show"
      ? room.state.show_until : room.state?.deadline;
    if (room.status === "playing" && timerDeadline) {
      const remaining = Math.max(0, Math.ceil(timerDeadline - Date.now() / 1000));
      status += ` · ${fa(Math.floor(remaining / 60))}:${fa(String(remaining % 60).padStart(2, "0"))}`;
    }
    head.append(el("h2", "", room.mode_info.name), el("span", "status-badge", status));
    panel.append(head);
    const code = el("div", "room-code", room.room_id);
    code.setAttribute("aria-label", `کد اتاق ${room.room_id}`);
    panel.append(code);
    const share = el("div", "button-row");
    share.append(button("اشتراک لینک اتاق", "", () => shareRoom(room)));
    share.append(button("کپی کد", "ghost", async () => {
      try { await navigator.clipboard.writeText(room.room_id); toast("کد اتاق کپی شد."); }
      catch { toast(`کد اتاق: ${room.room_id}`); }
    }));
    panel.append(share);
    panel.append(sectionTitle(`بازیکنان ${fa(room.players.length)} از ${fa(room.max_players || 6)}`, `حداقل ${fa(room.min_players)}`));
    const list = el("div", "player-list");
    room.players.forEach((player, index) => {
      const row = el("div", "player-row");
      const tag = el("div", "player-tag");
      tag.append(el("span", "player-index", fa(String(index + 1).padStart(2, "0"))), el("span", "", player.name));
      row.append(tag);
      const meta = el("span", "player-meta");
      if (player.id === room.owner_id) meta.append(el("span", "owner-badge", "سازنده"));
      if (room.status !== "lobby") meta.append(el("span", "player-score", `${fa(player.score)} امتیاز`));
      row.append(meta);
      list.append(row);
    });
    panel.append(list);
    if (room.status === "lobby") {
      const start = button("شروع بازی", "primary", async () => {
        try { const updated = await api(`/api/rooms/${room.room_id}/start`, { method: "POST", body: {} }); state.room = updated; renderRoom(updated); }
        catch (error) { if (!error.gate) toast(error.message); }
      }, !room.is_owner || room.players.length < room.min_players);
      panel.append(start);
      if (room.is_owner && room.players.length < room.min_players) panel.append(el("p", "muted", `برای شروع ${fa(room.min_players)} بازیکن لازم است.`));
      panel.append(button("خروج به فهرست مودها", "ghost", () => { state.room = null; clearRoomUrl(); renderHome(); }));
    } else {
      panel.append(renderGame(room));
    }
    screen.append(panel);
    if (focusKey) {
      const restored = screen.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`);
      if (restored) { if (focusValue !== null) restored.value = focusValue; restored.focus({ preventScroll: true }); }
    }
    if (room.status === "lobby" || room.status === "playing") startPolling(); else stopPolling();
  }
  function shareRoom(room) {
    const text = `برای بازی ${room.mode_info.name} به اتاق واژه‌لند بیا`;
    const shareUrl = `https://t.me/share/url?url=${encodeURIComponent(room.invite_url)}&text=${encodeURIComponent(text)}`;
    if (tg?.openTelegramLink) tg.openTelegramLink(shareUrl);
    else if (navigator.share) navigator.share({ title: "اتاق واژه‌لند", text, url: room.invite_url }).catch(() => {});
    else navigator.clipboard?.writeText(room.invite_url).then(() => toast("پیوند اتاق کپی شد.")).catch(() => toast("پیوند آماده‌ی کپی است."));
  }
  function action(room, body) {
    return api(`/api/rooms/${room.room_id}/action`, { method: "POST", body })
      .then(updated => { state.room = updated; renderRoom(updated); haptic("medium"); })
      .catch(error => { if (!error.gate) toast(error.message); });
  }
  function renderGame(room) {
    const section = el("section", "game-stage");
    const stateData = room.state || {};
    if (room.status === "ended" || stateData.phase === "ended") {
      section.append(el("div", "result-banner", stateData.result || "بازی به پایان رسید."));
      if (room.mode === "spy") {
        const spy = room.players.find(player => player.id === stateData.spy_revealed);
        section.append(el("p", "muted", `جاسوس: ${spy?.name || "—"}  ·  مکان: ${stateData.location_revealed || "—"}`));
      }
      const standings = [...room.players].sort((a, b) => b.score - a.score);
      const ranking = el("div", "finish-rankings");
      standings.forEach((player, index) => {
        const row = el("div", "finish-rank-row");
        row.append(el("span", "", `${fa(String(index + 1).padStart(2, "0"))} · ${player.name}`),
          el("strong", "", `${fa(player.score)} امتیاز`));
        ranking.append(row);
      });
      section.append(ranking);
      if (["normal", "blitz", "stealth"].includes(room.mode) && stateData.results?.length) {
        const rounds = el("div", "round-history");
        stateData.results.forEach(item => rounds.append(el("p", "muted",
          `دور ${item.round}: ${item.winner_name || "بدون برنده"} · ${item.word || "—"}`)));
        section.append(rounds);
      }
      if (room.mode === "wordle") {
        if (stateData.answer_revealed) section.append(el("p", "muted", `واژه‌ی پاسخ: ${stateData.answer_revealed}`));
        if (stateData.round_results?.length) {
          const rounds = el("div", "round-history");
          stateData.round_results.forEach(item => rounds.append(el("p", "muted",
            `دور ${fa(item.round)}: ${item.winner_name || "بدون برنده"} · ${item.word || "—"}`)));
          section.append(rounds);
        }
      }
      section.append(button("شروع دوباره‌ی همین مود", "primary", () => {
        state.room = null; clearRoomUrl(); openMode(room.mode);
      }));
      section.append(button("بازگشت به مودها", "ghost", () => { state.room = null; clearRoomUrl(); renderHome(); }));
      return section;
    }
    if (room.mode === "spy") return renderSpy(room, section);
    if (room.mode === "minesweeper") return renderMinesweeper(room, section);
    if (room.mode === "reaction") return renderReaction(room, section);
    if (room.mode === "memory") return renderMemory(room, section);
    if (room.mode === "wordle") return renderWordle(room, section);
    return renderWordRace(room, section);
  }
  function renderWordRace(room, section) {
    const prompt = room.state.prompt || "";
    section.append(el("div", "micro-label", `دور ${fa(room.state.round || 1)} از ${fa(room.state.total_rounds || 10)}`));
    section.append(el("h3", "", room.mode === "stealth" ? "از روی توضیح حدس بزن" : "واژه را سریع پیدا کن"));
    if (room.state.last_result) section.append(el("p", "round-note", room.state.last_result));
    section.append(el("div", "sequence-strip", prompt));
    section.append(el("p", "muted", `فرصت‌های باقی‌مانده: ${fa(Math.max(0, 5 - Number(room.private.my_attempts || 0)))}`));
    const input = el("input", "field"); input.dataset.focusKey = "guess"; input.placeholder = "پاسخت را بنویس"; input.maxLength = 80; input.autocomplete = "off";
    input.addEventListener("keydown", event => { if (event.key === "Enter") submit(); });
    const submit = () => { const text = input.value.trim(); if (text) action(room, { kind: "guess", text, round: room.state.round }); };
    section.append(input, button("ثبت حدس", "primary", submit));
    if (room.mode === "stealth") section.append(el("p", "muted", "حروف پاسخ نمایش داده نمی‌شوند؛ فقط توضیح را ببین."));
    return section;
  }
  function renderWordle(room, section) {
    section.append(el("div", "micro-label", `وردل · دور ${fa(room.state.round || 1)} از ${fa(room.state.total_rounds || 1)}`),
      el("h3", "", `واژه‌ی ${fa(room.state.word_length || 5)} حرفی را پیدا کن`));
    if (room.state.last_result) section.append(el("p", "round-note", room.state.last_result));
    const guesses = room.private.guesses || [];
    const grid = el("div", "guess-grid");
    for (let row = 0; row < room.state.max_guesses; row++) {
      const line = el("div", "guess-row");
      const guess = guesses[row];
      for (let col = 0; col < (room.state.word_length || 5); col++) {
        const tile = el("span", `guess-tile ${guess ? guess.tiles[col] : ""}`, guess ? [...guess.word][col] : "");
        line.append(tile);
      }
      grid.append(line);
    }
    section.append(grid);
    if (room.state.phase !== "ended" && guesses.length < room.state.max_guesses) {
      const input = el("input", "field"); input.dataset.focusKey = "guess"; input.maxLength = room.state.word_length || 5; input.autocomplete = "off"; input.placeholder = `واژه‌ی ${fa(room.state.word_length || 5)} حرفی`;
      const submit = () => { if (input.value.trim()) action(room, { kind: "guess", text: input.value.trim(), round: room.state.round }); };
      input.addEventListener("keydown", event => { if (event.key === "Enter") submit(); });
      section.append(input, button("ثبت حدس", "primary", submit));
    }
    section.append(el("p", "muted", `فرصت‌های استفاده‌شده: ${fa(guesses.length)} از ${fa(room.state.max_guesses)}`));
    return section;
  }
  function renderReaction(room, section) {
    section.append(el("div", "micro-label", "واکنش سریع"), el("h3", "", "نماد هدف را پیدا کن"));
    section.append(el("div", "sequence-strip", room.state.target || "…"));
    section.append(el("p", "muted", `پاسخ‌ها: ${fa(room.state.responded_count || 0)} از ${fa(room.players.length)} · سریع‌ترها امتیاز بیشتری می‌گیرند.`));
    const grid = el("div", "symbol-grid");
    (room.state.choices || []).forEach((symbol, index) => {
      const pick = button(symbol, "symbol-button", () => action(room, { kind: "reaction_pick", index }), room.private.responded);
      grid.append(pick);
    });
    section.append(grid);
    return section;
  }
  function renderMemory(room, section) {
    section.append(el("div", "micro-label", "حافظه"), el("h3", "", "الگو را بازسازی کن"));
    if (room.state.phase === "show") {
      section.append(el("p", "muted", "چند لحظه نگاه کن؛ بعد نمادها پنهان می‌شوند."));
      section.append(el("div", "sequence-strip", (room.state.sequence || []).join("  ")));
    } else {
      section.append(el("p", "muted", `الگو را به همان ترتیب انتخاب کن. پاسخ‌ها: ${fa(room.state.submitted_count || 0)} از ${fa(room.players.length)}`));
      const strip = el("div", "sequence-strip", state.draft.join("  ") || "—  —  —  —");
      section.append(strip);
      const grid = el("div", "symbol-grid");
      (room.state.choices || []).forEach(symbol => {
        grid.append(button(symbol, "symbol-button", () => {
          if (state.draft.length < 4) state.draft.push(symbol);
          renderRoom(room, true);
        }, room.private.submitted !== null && room.private.submitted !== undefined));
      });
      section.append(grid);
      const controls = el("div", "button-row");
      controls.append(button("پاک‌کردن", "ghost", () => { state.draft = []; renderRoom(room); }));
      controls.append(button("ثبت الگو", "primary", () => {
        if (state.draft.length !== 4) { toast("چهار نماد را انتخاب کن."); return; }
        action(room, { kind: "memory_submit", sequence: [...state.draft] });
        state.draft = [];
      }, room.private.submitted !== null && room.private.submitted !== undefined));
      section.append(controls);
    }
    return section;
  }
  function renderMinesweeper(room, section) {
    const board = room.private?.board || { size: 8, mine_count: 10, revealed: {}, flags: [], status: "playing" };
    const revealed = board.revealed || {};
    const flags = new Set(board.flags || []);
    const mines = new Set(board.mines || []);
    const locked = board.status !== "playing" || room.status === "ended";
    const statusText = { playing: "در حال پاک‌سازی", won: "پاک‌سازی موفق", lost: "مین فعال شد", timeout: "زمان تمام شد" };
    section.append(el("div", "micro-label", "مین‌روب · شبکه‌ی ۸ در ۸"),
      el("h3", "", "شبکه را با دقت باز کن"),
      el("p", "muted", "عدد هر خانه، تعداد مین‌های اطراف را می‌گوید. نگه‌داشتن انگشت روی خانه هم آن را علامت می‌زند."));
    const scoreRow = el("div", "mine-status-row");
    scoreRow.append(el("strong", "", statusText[board.status] || "آماده"),
      el("span", "", `علامت‌ها ${fa(flags.size)} از ${fa(board.mine_count)}`),
      el("span", "", `${fa(board.score || 0)} امتیاز`));
    section.append(scoreRow);
    const controls = el("div", "button-row mine-controls");
    controls.append(button(state.mineFlagMode ? "حالت علامت روشن" : "علامت‌گذاری مین", state.mineFlagMode ? "pink" : "ghost", () => {
      state.mineFlagMode = !state.mineFlagMode;
      renderRoom(room, true);
    }, locked));
    controls.append(button("راهنمای کوتاه", "ghost", () => toast("از عددهای اطراف برای پیدا کردن خانه‌های امن استفاده کن.")));
    section.append(controls);
    const grid = el("div", "mine-grid");
    for (let cell = 0; cell < 64; cell++) {
      const isRevealed = Object.prototype.hasOwnProperty.call(revealed, String(cell));
      const isMine = mines.has(cell);
      const isFlagged = flags.has(cell);
      const cellClass = `mine-cell${isRevealed ? " revealed" : ""}${isFlagged ? " flagged" : ""}${isMine ? " mine" : ""}`;
      const label = isRevealed ? (isMine ? "مین" : `عدد ${revealed[cell]}`) : isFlagged ? "علامت مین" : `خانه ${cell + 1} بسته`;
      let longPressed = false;
      let longPressTimer = null;
      const tile = button(isMine ? "×" : isFlagged ? "⚑" : isRevealed && revealed[cell] ? String(revealed[cell]) : "",
        `${cellClass} ${isRevealed && !isMine && revealed[cell] ? `number-${revealed[cell]}` : ""}`,
        () => {
          if (longPressed) { longPressed = false; return; }
          action(room, { kind: state.mineFlagMode ? "mine_flag" : "mine_reveal", cell });
        }, locked || (isRevealed && !isMine));
      tile.setAttribute("aria-label", label);
      tile.addEventListener("pointerdown", () => {
        if (!locked && !isRevealed) longPressTimer = setTimeout(() => {
          longPressed = true;
          action(room, { kind: "mine_flag", cell });
        }, 520);
      });
      ["pointerup", "pointercancel", "pointerleave"].forEach(type => tile.addEventListener(type, () => clearTimeout(longPressTimer)));
      tile.addEventListener("contextmenu", event => {
        event.preventDefault();
        if (!longPressed && !locked && !isRevealed) action(room, { kind: "mine_flag", cell });
      });
      grid.append(tile);
    }
    section.append(grid);
    if (board.status === "lost") section.append(el("div", "result-banner danger-banner", "مین پیدا شد. صفحه‌ی خودت تمام شد؛ نتیجه‌ی گروه را در پایان می‌بینی."));
    else if (board.status === "won") section.append(el("div", "result-banner", "شبکه را کامل پاک‌سازی کردی. امتیاز پاک‌سازی ثبت شد."));
    return section;
  }
  function renderSpy(room, section) {
    const current = room.private || {};
    const phase = room.state.phase;
    const phaseNames = { discussion: "پرس‌وجو و گفت‌وگو", vote: "رأی‌گیری محرمانه", ended: "نتیجه‌ی عملیات" };
    section.append(el("div", "spy-phase-head"), el("div", "micro-label", "جاسوس · بازی نقش پنهان"),
      el("h3", "", phaseNames[phase] || "آماده‌سازی"));
    const phaseHead = section.querySelector(".spy-phase-head");
    if (room.state.deadline && phase !== "ended") {
      const seconds = Math.max(0, Math.ceil(room.state.deadline - Date.now() / 1000));
      phaseHead.append(el("span", "spy-clock", `${fa(Math.floor(seconds / 60))}:${fa(String(seconds % 60).padStart(2, "0"))}`));
    }
    if (current.role) {
      const role = el("div", `role-card ${current.role === "civilian" ? "civilian" : ""}`);
      role.append(el("small", "", current.role === "spy" ? "نقش تو · محرمانه" : "نقش تو · شهروند"),
        el("strong", "", current.role === "spy" ? "تو جاسوسی" : current.location || "—"),
        el("p", "", current.role === "spy"
          ? "با پاسخ‌های محتاطانه خودت را لو نده. از سؤال‌ها مکان را کشف کن یا پیش از رأی آن را حدس بزن."
          : `دسته: ${current.category || "—"} · با سؤال‌های دقیق جاسوس را پیدا کنید.`));
      section.append(role);
    }
    if (phase === "discussion") {
      const turnUser = room.players.find(player => player.id === room.state.current_turn_user_id);
      section.append(el("div", "spy-instructions", turnUser
        ? `نوبت پرسش: ${turnUser.name} · ${fa(room.state.turn_index + 1)} از ${fa(room.state.total_turns)}. سؤال را از یک بازیکن مشخص بپرسید.`
        : "نوبت پرسش‌ها تمام شد؛ گفت‌وگو را مرور کنید."));
      const feed = el("div", "feed");
      (room.state.questions || []).forEach((item, index) => {
        const card = el("article", "spy-question-card");
        const line = el("div", "feed-item");
        line.append(el("strong", "", item.name), document.createTextNode(item.text));
        card.append(line);
        (item.answers || []).forEach(answer => {
          const reply = el("div", "spy-answer");
          reply.append(el("strong", "", answer.name), document.createTextNode(answer.text));
          card.append(reply);
        });
        const answered = (current.answered_questions || []).includes(index);
        if (item.target_id === room.user_id && !(item.answers || []).length && !answered) {
          const answer = el("input", "field"); answer.dataset.focusKey = `spy-answer-${index}`;
          answer.maxLength = 120; answer.placeholder = "پاسخ کوتاه و طبیعی…";
          const submitAnswer = () => {
            const text = answer.value.trim();
            if (text) action(room, { kind: "question_answer", question_index: index, text });
          };
          answer.addEventListener("keydown", event => { if (event.key === "Enter") submitAnswer(); });
          card.append(answer, button("پاسخ به این سؤال", "ghost", submitAnswer));
        }
        feed.append(card);
      });
      if (!feed.childNodes.length) feed.append(el("div", "empty-state", "اتاق ساکت است؛ اولین سؤال را بپرس."));
      section.append(feed);
      if (room.state.current_turn_user_id === room.user_id && (current.my_question_count || 0) < 2 && room.state.pending_question === null) {
        const question = el("input", "field"); question.dataset.focusKey = "spy-question"; question.maxLength = 160; question.placeholder = "سؤالی بپرس که مکان را لو ندهد…";
        const target = document.createElement("select"); target.className = "field"; target.dataset.focusKey = "spy-target";
        target.append(new Option("انتخاب بازیکن برای پاسخ", ""));
        room.players.filter(player => player.id !== room.user_id).forEach(player => target.append(new Option(player.name, String(player.id))));
        const ask = () => { const text = question.value.trim(); if (text && target.value) action(room, { kind: "question", text, target_id: Number(target.value) }); };
        question.addEventListener("keydown", event => { if (event.key === "Enter") ask(); });
        section.append(target, question, button(`ارسال سؤال · ${fa(2 - (current.my_question_count || 0))} باقی‌مانده`, "primary", ask),
          button("رد کردن نوبت", "ghost", () => action(room, { kind: "skip_turn" })));
      } else if (room.state.pending_question !== null) section.append(el("p", "muted", "تا پاسخ بازیکن انتخاب‌شده، نوبت بعدی شروع نمی‌شود."));
      else if (room.state.current_turn_user_id !== room.user_id) section.append(el("p", "muted", "وقتی نوبتت برسد، اینجا می‌توانی سؤال بپرسی یا نوبت را رد کنی."));
      else section.append(el("p", "muted", "دو نوبت پرسشت را استفاده کرده‌ای؛ گفت‌وگو را دنبال کن."));
      if (current.role === "spy") {
        const guess = el("input", "field"); guess.dataset.focusKey = "spy-guess"; guess.maxLength = 60; guess.placeholder = "حدس مکان؛ فقط برای جاسوس";
        section.append(guess, button("حدس مکان", "pink", () => { if (guess.value.trim()) action(room, { kind: "guess_location", text: guess.value.trim() }); }));
      }
    } else if (phase === "vote") {
      section.append(el("div", "spy-instructions", "هر بازیکن یک رأی محرمانه دارد. اگر رأی‌ها مساوی شوند یا زمان تمام شود، جاسوس فرار می‌کند."),
        el("p", "muted", `رأی ثبت‌شده: ${fa(room.state.votes_count || 0)} از ${fa(room.players.length)}`));
      const choices = el("div", "vote-grid");
      room.players.filter(player => player.id !== room.user_id).forEach(player => {
        const vote = button(player.name, `vote-button ${room.state.my_vote === player.id ? "selected" : ""}`,
          () => action(room, { kind: "vote", target_id: player.id }), room.state.my_vote !== null && room.state.my_vote !== undefined);
        choices.append(vote);
      });
      section.append(choices);
    } else if (phase === "ended") {
      section.append(el("div", "result-banner", room.state.result || "بازی تمام شد."));
    }
    return section;
  }
  function showRoomTab() {
    state.view = "room";
    setDock("room");
    if (state.room) { renderRoom(state.room); return; }
    stopPolling(); clearScreen();
    const panel = el("section", "panel");
      panel.append(el("div", "micro-label", "پیوستن به اتاق"), el("h2", "", "ورود با کد اتاق"),
      el("p", "muted", "کد شانزده‌رقمی لینک اتاق را وارد کن؛ ورود به اتاق به عضویت کانال نیاز دارد."));
    const input = el("input", "field"); input.dataset.focusKey = "room-code"; input.maxLength = 16; input.placeholder = "مثلاً 4A91C0F2B7D3E5A6"; input.autocomplete = "off"; input.style.direction = "ltr"; input.style.textAlign = "center";
    input.addEventListener("input", () => { input.value = input.value.toUpperCase().replace(/[^0-9A-F]/g, ""); });
    input.addEventListener("keydown", event => { if (event.key === "Enter") openRoomByCode(input.value); });
    panel.append(input, button("ورود به اتاق", "primary", () => openRoomByCode(input.value)));
    screen.append(panel);
  }
  async function showProfile() {
    state.view = "profile"; setDock("profile"); stopPolling(); clearScreen();
    const panel = el("section", "panel");
    panel.append(el("div", "micro-label", "پروفایل بازیکن"), el("h2", "", state.user?.first_name || "بازیکن"),
      el("p", "muted", state.user?.username ? `@${state.user.username}` : `شناسه تلگرام ${state.user?.id || "—"}`),
      button("بازگشت به مودها", "ghost", renderHome));
    screen.append(panel);
    const history = el("section", "panel room-history");
    history.append(sectionTitle("اتاق‌های اخیر", "بازی‌های من"));
    const loading = el("p", "muted", "در حال دریافت اتاق‌ها…");
    history.append(loading); screen.append(history);
    try {
      const response = await api("/api/my-rooms");
      if (state.view !== "profile") return;
      loading.remove();
      if (!response.rooms.length) {
        history.append(el("div", "empty-state", "هنوز وارد اتاقی نشده‌ای. یک مود انتخاب کن و اتاق بساز."));
        return;
      }
      response.rooms.forEach(room => {
        const card = el("article", "history-card");
        const status = room.status === "lobby" ? "در انتظار بازیکن" : room.status === "playing" ? "بازی در جریان" : "پایان‌یافته";
        card.append(el("div", "history-copy", `${room.mode_info.name} · ${status}`),
          el("p", "muted", `${fa(room.players.length)} بازیکن · کد ${room.room_id}`),
          button(room.status === "ended" ? "دیدن نتیجه" : "بازگشت به اتاق", "ghost", () => {
            state.room = room; setRoomUrl(room.room_id); renderRoom(room);
          }));
        history.append(card);
      });
    } catch (error) {
      loading.textContent = error.message || "فهرست اتاق‌ها بارگیری نشد.";
    }
  }
  function showInviteRoom(roomId) {
    return api(`/api/rooms/${roomId}/join`, { method: "POST", body: {} });
  }
  async function bootstrap(recheck = false) {
    try {
      const response = await api("/api/me");
      state.user = response.user; state.modes = response.modes;
      if (!recheck) {
        const roomId = new URLSearchParams(window.location.search).get("room");
        if (roomId && /^[0-9A-Fa-f]{16}$/.test(roomId)) {
          const room = await showInviteRoom(roomId.toUpperCase());
          state.room = room; setRoomUrl(room.room_id); renderRoom(room); return;
        }
      }
      renderHome();
    } catch (error) {
      setOnline(false);
      if (error.gate) return;
      clearScreen();
      const panel = el("section", "panel");
      panel.append(el("div", "micro-label", "مشکل در اتصال"), el("h2", "", "بازی داخل تلگرام باز نشد"),
        el("p", "muted", error.message || "لطفاً مینی‌اپ را از دکمه‌ی ربات در تلگرام باز کن."),
        button("تلاش دوباره", "primary", () => bootstrap(true)));
      screen.append(panel);
    }
  }

  document.getElementById("home-button").addEventListener("click", () => { state.room = null; clearRoomUrl(); renderHome(); });
  document.querySelectorAll(".dock-item").forEach(item => item.addEventListener("click", () => {
    if (item.dataset.view === "games") renderHome();
    else if (item.dataset.view === "room") showRoomTab();
    else showProfile();
  }));
  tg?.BackButton?.onClick?.(() => {
    if (state.room) { state.room = null; clearRoomUrl(); renderHome(); }
    else renderHome();
  });
  bootstrap();
})();
