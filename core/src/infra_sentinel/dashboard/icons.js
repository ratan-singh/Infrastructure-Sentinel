// Line icons for the dashboard, drawn here (24 x 24, stroked with currentColor) and built as DOM nodes, so they need
// no image files, no fonts and nothing the Content-Security-Policy would refuse.
const NS = "http://www.w3.org/2000/svg";

// Each icon is a list of [element, attributes].
const ICONS = {
  overview: [["rect", { x: 3, y: 3, width: 7.5, height: 7.5, rx: 2 }], ["rect", { x: 13.5, y: 3, width: 7.5, height: 7.5, rx: 2 }],
    ["rect", { x: 3, y: 13.5, width: 7.5, height: 7.5, rx: 2 }], ["rect", { x: 13.5, y: 13.5, width: 7.5, height: 7.5, rx: 2 }]],
  incidents: [["path", { d: "M12 3.5 2.8 19.5h18.4L12 3.5z" }], ["path", { d: "M12 10v4.2" }], ["path", { d: "M12 17.2v.1" }]],
  readiness: [["path", { d: "M12 3 4.5 6v5.5c0 4.6 3.1 8.2 7.5 9.5 4.4-1.3 7.5-4.9 7.5-9.5V6L12 3z" }], ["path", { d: "m8.8 12.2 2.3 2.3 4.3-4.6" }]],
  hosts: [["rect", { x: 3, y: 4, width: 18, height: 7, rx: 2 }], ["rect", { x: 3, y: 13, width: 18, height: 7, rx: 2 }],
    ["path", { d: "M7 7.5h.1M7 16.5h.1M11 7.5h6M11 16.5h6" }]],
  services: [["circle", { cx: 12, cy: 12, r: 8.5 }], ["path", { d: "M3.5 12h17M12 3.5c2.4 2.3 3.6 5.1 3.6 8.5s-1.2 6.2-3.6 8.5c-2.4-2.3-3.6-5.1-3.6-8.5S9.6 5.8 12 3.5z" }]],
  notifications: [["path", { d: "M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15L6 16.5z" }], ["path", { d: "M10 20.5a2 2 0 0 0 4 0" }]],
  admin: [["circle", { cx: 12, cy: 12, r: 3 }], ["path", { d: "M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7" }]],
  cpu: [["rect", { x: 6, y: 6, width: 12, height: 12, rx: 2 }], ["rect", { x: 9.5, y: 9.5, width: 5, height: 5, rx: 1 }],
    ["path", { d: "M9.5 3v3M14.5 3v3M9.5 18v3M14.5 18v3M3 9.5h3M3 14.5h3M18 9.5h3M18 14.5h3" }]],
  memory: [["rect", { x: 3, y: 7, width: 18, height: 10, rx: 1.5 }], ["path", { d: "M7 10.5v3M10.5 10.5v3M14 10.5v3M17.5 10.5v3M6 17v2.5M18 17v2.5" }]],
  disk: [["path", { d: "M4 13.5 6.4 6a2 2 0 0 1 1.9-1.4h7.4A2 2 0 0 1 17.6 6l2.4 7.5" }], ["rect", { x: 3.5, y: 13.5, width: 17, height: 6, rx: 2 }], ["path", { d: "M7.5 16.5h.1M11 16.5h.1" }]],
  load: [["path", { d: "M3 12h3.5l2.5-6 4 12 2.5-6H21" }]],
  uptime: [["circle", { cx: 12, cy: 12, r: 8.5 }], ["path", { d: "M12 7.5V12l3 2" }]],
  swap: [["path", { d: "M8 4v15M4.5 7.5 8 4l3.5 3.5M16 20V5M12.5 16.5 16 20l3.5-3.5" }]],
  temperature: [["path", { d: "M10 13.5V5a2 2 0 1 1 4 0v8.5a4 4 0 1 1-4 0z" }], ["path", { d: "M12 16.8v-6" }]],
  network: [["path", { d: "M7 20V7M3.5 10.5 7 7l3.5 3.5M17 4v13M13.5 13.5 17 17l3.5-3.5" }]],
  io: [["ellipse", { cx: 12, cy: 6, rx: 7.5, ry: 2.8 }], ["path", { d: "M4.5 6v12c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8V6M4.5 12c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8" }]],
  platform: [["rect", { x: 3, y: 4, width: 18, height: 12.5, rx: 2 }], ["path", { d: "M8.5 20.5h7M12 16.5v4" }]],
  server: [["rect", { x: 3.5, y: 4, width: 17, height: 12, rx: 2.5 }], ["path", { d: "M8.5 20h7M12 16v4" }], ["circle", { cx: 12, cy: 10, r: 2.4 }],
    ["path", { d: "M12 6.4v1.2M12 12.4v1.2M8.4 10h1.2M14.4 10h1.2" }]],
  container: [["path", { d: "M12 3 20 7.5v9L12 21l-8-4.5v-9L12 3z" }], ["path", { d: "M4 7.5 12 12l8-4.5M12 12v9" }]],
  plug: [["path", { d: "M9 3v4.5M15 3v4.5M6.5 7.5h11v3.5a5.5 5.5 0 0 1-11 0V7.5zM12 16.5V21" }]],
  unit: [["rect", { x: 4, y: 4, width: 16, height: 16, rx: 3 }], ["path", { d: "m9 9.5 2.5 2.5L9 14.5M13 14.5h3" }]],
  clock: [["circle", { cx: 12, cy: 12, r: 8.5 }], ["path", { d: "M12 7v5h4" }]],
  kernel: [["path", { d: "M12 3.5 19.5 8v8L12 20.5 4.5 16V8L12 3.5z" }], ["circle", { cx: 12, cy: 12, r: 2.5 }]],
  processes: [["path", { d: "M4 6h16M4 12h10M4 18h13" }]],
  storage: [["rect", { x: 3.5, y: 4, width: 17, height: 6.5, rx: 2 }], ["rect", { x: 3.5, y: 13.5, width: 17, height: 6.5, rx: 2 }], ["path", { d: "M16.5 7.2h.1M16.5 16.8h.1" }]],
  check: [["path", { d: "m5 12.5 4.5 4.5L19 7.5" }]],
  alert: [["circle", { cx: 12, cy: 12, r: 8.5 }], ["path", { d: "M12 7.5v5.5M12 16.3v.1" }]],
  sparkle: [["path", { d: "M12 3.5c.7 3.9 2.6 5.8 6.5 6.5-3.9.7-5.8 2.6-6.5 6.5-.7-3.9-2.6-5.8-6.5-6.5 3.9-.7 5.8-2.6 6.5-6.5zM18.5 15.5c.3 1.6 1 2.3 2.5 2.5-1.5.3-2.2 1-2.5 2.5-.3-1.5-1-2.2-2.5-2.5 1.5-.2 2.2-.9 2.5-2.5z" }]],
  latency: [["path", { d: "M4 18a8 8 0 1 1 16 0" }], ["path", { d: "m12 18 3.5-5" }]],
  back: [["path", { d: "M15 5.5 8.5 12l6.5 6.5" }]],
  search: [["circle", { cx: 11, cy: 11, r: 6.5 }], ["path", { d: "m16 16 4.5 4.5" }]],
  plus: [["path", { d: "M12 5v14M5 12h14" }]],
  trend: [["path", { d: "M3.5 17.5 9 12l4 4 7.5-8" }], ["path", { d: "M15 8h5.5v5.5" }]],
  wrench: [["path", { d: "M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.8-3.8a6 6 0 0 1-7.9 7.9l-6.9 6.9a2.1 2.1 0 0 1-3-3l6.9-6.9a6 6 0 0 1 7.9-7.9l-3.8 3.8z" }]],
  link: [["path", { d: "M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7" }], ["path", { d: "M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7" }]],
  shield: [["path", { d: "M12 3 4.5 6v5.5c0 4.6 3.1 8.2 7.5 9.5 4.4-1.3 7.5-4.9 7.5-9.5V6L12 3z" }]],
};

export function icon(name, cls = "icon") {
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", cls);
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.8");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  for (const [tag, attrs] of ICONS[name] || ICONS.alert) {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    svg.append(node);
  }
  return svg;
}
