"use strict";

(() => {
  const panel = document.querySelector("#agent-graph");
  const canvas = document.querySelector("#agent-graph-canvas");
  const summary = document.querySelector("#agent-graph-summary");
  const detail = document.querySelector("#agent-graph-selection");
  const openRun = document.querySelector("#agent-graph-run");
  const svg = "http://www.w3.org/2000/svg";
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const compact = matchMedia("(max-width: 680px)");
  const names = {design:"설계", research:"검색·REA", implementation:"구현",
    verification:"검증", deployment:"배포", maintenance:"가비지 컬렉터"};
  const statuses = {queued:"배정 대기", waiting:"선행 작업 대기", candidate:"인계 대기",
    running:"실행 중", blocked:"중단", complete:"완료", cancelled:"취소"};
  const nodesWide = {
    design:[117,155], research:[253,321], implementation:[367,155],
    verification:[624,155], deployment:[875,155], maintenance:[795,321]
  };
  const nodesNarrow = {
    design:[111,67], research:[261,171], implementation:[111,269],
    verification:[111,432], deployment:[111,595], maintenance:[258,648]
  };
  const edges = [
    ["design","implementation"], ["implementation","verification"], ["verification","deployment"],
    ["design","research","secondary"], ["research","implementation","secondary"],
    ["verification","implementation","return"], ["deployment","implementation","return"],
    ["design","deployment","secondary"], ["deployment","maintenance","secondary"]
  ];
  const records = new Map(), dots = new Map(), routes = new Map(), labels = new Map(), observedRoutes = new Map();
  const colors = {running:"#11786d", waiting:"#ad570b", blocked:"#9f3458", transit:"#3a67b7",
    complete:"#3c579a", cancelled:"#626b7b"};
  const drift = {
    queued:{x:2.4,y:.8,period:4300}, waiting:{x:.9,y:2.5,period:5000},
    candidate:{x:2.1,y:1.8,period:3300}, blocked:{x:2.8,y:.6,period:2100},
    complete:{x:1.3,y:1.3,period:5400}, cancelled:{x:1.2,y:.5,period:6000}
  };
  const travelTime = 2400;
  let selected = null, layout = nodesWide, frame = 0;

  function element(type, attrs = {}, text = "") {
    const result = document.createElementNS(svg, type);
    for (const [key, value] of Object.entries(attrs)) result.setAttribute(key, value);
    if (text) result.textContent = text;
    return result;
  }

  function connection(from, to, kind) {
    const [x,y] = layout[from], [u,v] = layout[to];
    const small = compact.matches;
    if (small) {
      if (from === "design" && to === "deployment") {
        return `M ${x-54} ${y} C 12 ${y} 12 ${v} ${u-54} ${v}`;
      }
      if (kind === "return") {
        const side = from === "deployment" ? 226 : 192;
        return `M ${x+54} ${y+12} C ${side} ${y+12} ${side} ${v+12} ${u+54} ${v+12}`;
      }
      if (kind === "secondary") {
        const sign = u > x ? 1 : -1;
        return `M ${x+54*sign} ${y+8} C ${x+90*sign} ${y+8} ${u-90*sign} ${v-8} ${u-54*sign} ${v-8}`;
      }
      return `M ${x} ${y+31} L ${u} ${v-31}`;
    }
    if (kind === "return") {
      const depth = from === "deployment" ? 129 : 84;
      return `M ${x} ${y+30} C ${x} ${y+depth} ${u} ${v+depth} ${u} ${v+30}`;
    }
    if (from === "design" && to === "deployment") {
      return `M ${x} ${y-30} C ${x+105} 15 ${u-108} 15 ${u} ${v-30}`;
    }
    if (kind === "secondary") return `M ${x} ${y+(v>y?30:-30)} L ${u} ${v+(v>y?-30:30)}`;
    return `M ${x+66} ${y} L ${u-66} ${v}`;
  }

  function redraw() {
    layout = compact.matches ? nodesNarrow : nodesWide;
    canvas.setAttribute("viewBox", compact.matches ? "0 0 360 710" : "0 0 1000 397");
    canvas.replaceChildren(element("title", {id:"agent-flow-title"}, "GitDoc 에이전트 실행 흐름"));
    const defs = element("defs");
    const arrow = element("marker", {id:"agent-flow-arrow", viewBox:"0 0 8 8", refX:7, refY:4,
      markerWidth:6, markerHeight:6, orient:"auto"});
    arrow.append(element("path", {d:"M 0 0 L 8 4 L 0 8 Z", class:"flow-arrow"}));
    defs.append(arrow);
    canvas.append(defs);
    routes.clear();
    observedRoutes.clear();
    labels.clear();
    for (const [from,to,kind] of edges) {
      const edge = element("path", {d:connection(from,to,kind), "marker-end":"url(#agent-flow-arrow)",
        class:`flow-edge ${kind || ""}`, "data-edge":`${from}:${to}`});
      routes.set(`${from}:${to}`,edge);
      canvas.append(edge);
    }
    for (const [node,[x,y]] of Object.entries(layout)) {
      const group = element("g", {class:"flow-node", "data-node":node});
      const half = compact.matches ? 54 : 66;
      group.append(element("rect", {x:x-half,y:y-30,width:2*half,height:60,rx:14}),
        element("text", {x,y:y-5,class:"flow-label"}, names[node]));
      const label = element("text", {x,y:y+15,class:"flow-count"});
      group.append(label);
      labels.set(node,label);
      canvas.append(group);
    }
    dots.clear();
    paint(performance.now());
  }

  function stage(run, pool) {
    if (run.node && names[run.node]) return run.node;
    const byName = Object.keys(names).find(key => names[key] === run.stage);
    if (byName) return byName;
    if (run.stage === "배포 준비" || pool.label === "배포") return "deployment";
    if (pool.label === "가비지 컬렉터") return "maintenance";
    if (pool.label === "구현") return "design";
    return null;
  }

  function phaseFor(id) {
    let hash = 0;
    for (const character of id) hash = (Math.imul(hash, 31) + character.charCodeAt(0)) >>> 0;
    return (hash % 1024) * (2*Math.PI/1024);
  }

  function collect(pools) {
    const now = performance.now();
    const seen = new Set();
    let observed = 0;
    for (const pool of pools.filter(item => !item.historical && !item.unavailable)) {
      for (const run of pool.runs) {
        const id = run.thread, node = stage(run, pool);
        if (!id || !node || !statuses[run.kind]) continue;
        const previous = records.get(id);
        const terminal = run.kind === "complete" || run.kind === "cancelled";
        if (terminal && !previous) continue; // The graph shows completed transitions seen in this session.
        seen.add(id);
        if (!terminal) observed++;
        const changed = previous && previous.node !== node;
        const transit = changed && !motion.matches ? {from:previous.node, until:now+travelTime} :
          (previous?.transit?.until > now ? previous.transit : null);
        records.set(id, {run,node,transit, phase:previous?.phase ?? phaseFor(id),
          terminalAt:terminal ? previous.terminalAt || now : null});
      }
    }
    for (const id of records.keys()) {
      if (!seen.has(id)) {
        dots.get(id)?.remove();
        dots.delete(id);
        records.delete(id);
      }
    }
    summary.textContent = observed ? `추적 중인 실행 ${observed}건` : "표시할 진행 중인 실행이 없습니다.";
    if (!records.has(selected)) {
      selected = records.keys().next().value || null;
    }
    updateSelection();
    if (!panel.hidden) start();
  }

  function updateSelection() {
    const item = records.get(selected);
    openRun.hidden = !(item?.run.url && /^\/gitdoc-progress\?worker=[0-9]+&thread=[a-f0-9-]{36}$/.test(item.run.url));
    if (!openRun.hidden) openRun.href = item.run.url;
    detail.textContent = item ? [item.run.title,names[item.node],statuses[item.run.kind],
      ...((item.run.waiting_for || []).map(row=>row.text)),item.run.detail].filter(Boolean).join(" · ") :
      "작업 점을 선택하면 실행 정보를 볼 수 있습니다.";
  }

  function position(item, index, now) {
    const [x,y] = layout[item.node];
    if (item.transit?.until > now && !motion.matches) {
      const t = 1 - (item.transit.until-now)/travelTime;
      const key = `${item.transit.from}:${item.node}`;
      let route = routes.get(key) || observedRoutes.get(key);
      if (!route) {
        const [u,v] = layout[item.transit.from];
        route = element("path", {d:`M ${u} ${v} Q ${(x+u)/2} ${Math.min(v,y)-30} ${x} ${y}`,
          class:"flow-edge secondary", "data-observed-edge":key});
        canvas.insertBefore(route,canvas.querySelector(".flow-node"));
        observedRoutes.set(key,route);
      }
      const p=route.getPointAtLength(route.getTotalLength()*Math.max(0,Math.min(1,t)));
      return [p.x,p.y,"transit"];
    }
    const kind = item.run.kind;
    if (kind === "running") {
      const angle = (motion.matches ? 0 : now/650)+index*1.05;
      return [x + Math.cos(angle)*(compact.matches?63:75), y + Math.sin(angle)*42,"running"];
    }
    const profile = drift[kind];
    const angle = now * (2*Math.PI/profile.period) + item.phase;
    const dx = motion.matches ? 0 : profile.x * Math.cos(angle);
    const dy = motion.matches ? 0 : profile.y * Math.sin(angle);
    if (item.terminalAt) {
      return [x+(compact.matches?63:76)+Math.floor(index/4)*11+dx, y-7+(index%4)*10+dy, kind];
    }
    if (compact.matches) return [x-31+(index%6)*11+dx,y-43-Math.floor(index/6)*11+dy,kind];
    return [x-80-Math.floor(index/6)*11+dx,y-19+(index%6)*9+dy,kind];
  }

  function paint(now) {
    const present = new Map();
    const statusCounts = new Map();
    const routeKeys = new Set();
    for (const [id,item] of records) {
      if (item.terminalAt && now-item.terminalAt>16000) {
        dots.get(id)?.remove();
        dots.delete(id);
        records.delete(id);
        continue;
      }
      const lane = item.terminalAt ? "terminal" : item.run.kind === "running" ? "running" : "waiting";
      const key = `${item.node}:${lane}`;
      const i = present.get(key) || 0;
      present.set(key,i+1);
      const [x,y,state] = position(item,i,now);
      if (state === "transit") routeKeys.add(`${item.transit.from}:${item.node}`);
      if (!item.terminalAt) {
        const key = `${item.node}:${item.run.kind === "running" ? "running" : "waiting"}`;
        statusCounts.set(key,(statusCounts.get(key)||0)+1);
      }
      let dot = dots.get(id);
      if (!dot) {
        dot = element("g", {class:"flow-task", tabindex:0, role:"button", "data-thread":id});
        dot.append(element("circle", {r:9,class:"flow-hit"}),element("circle", {r:5,class:"flow-dot"}));
        const choose = () => { selected=id; updateSelection(); start(); };
        dot.addEventListener("click", choose);
        dot.addEventListener("keydown", e => {
          if (e.key==="Enter" || e.key===" ") {e.preventDefault();choose();}
        });
        dots.set(id,dot);
        canvas.append(dot);
      }
      const label = `${item.run.title} · ${names[item.node]} · ${statuses[item.run.kind]}`;
      const pressed = String(id === selected);
      if (dot.getAttribute("aria-label") !== label) dot.setAttribute("aria-label", label);
      if (dot.getAttribute("aria-pressed") !== pressed) dot.setAttribute("aria-pressed", pressed);
      if (dot.dataset.motion !== state) {
        dot.dataset.motion = state;
        dot.style.setProperty("--task",colors[state] || colors.waiting);
      }
      dot.setAttribute("transform",`translate(${x} ${y})`);
    }
    for (const [key,path] of observedRoutes) {
      if (!routeKeys.has(key)) {
        path.remove();
        observedRoutes.delete(key);
      }
    }
    for (const [node,label] of labels) {
      const active=statusCounts.get(`${node}:running`) || 0;
      const waiting=statusCounts.get(`${node}:waiting`) || 0;
      const text = active || waiting ? `실행 ${active} · 대기 ${waiting}` : "실행 없음";
      if (label.textContent !== text) label.textContent = text;
    }
  }

  function tick(now) {
    frame=0;
    if (panel.hidden || document.hidden) return;
    paint(now);
    if (!motion.matches && records.size) start();
  }
  function start() {
    if (!frame && !panel.hidden && !document.hidden) frame=requestAnimationFrame(tick);
  }
  compact.addEventListener("change", redraw);
  motion.addEventListener("change", start);
  document.addEventListener("visibilitychange", start);
  function unavailable() {
    summary.textContent = "최신 상태를 확인할 수 없습니다. 마지막 관측 화면입니다.";
  }
  window.gitdocAgentGraph = {collect, start, unavailable};
  redraw();
})();
