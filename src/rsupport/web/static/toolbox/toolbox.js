// Fire's Toolbox: the parts every tool shares. Built in the toolbox hub (kit/src) and copied here
// by its `npm run sync`, so change it there, not here.
//   <toolbox-button current="nameplate">  the hub button; hovering it folds out all the tools
//   <toolbox-banner current="nameplate">  the strip that advertises the other tools
//   <toolbox-logo tool="nameplate">       one tool's logo
// Every link stays in the same tab.
//
// The list of tools is not fixed here. The hub publishes it as toolbox.json next to its page, and
// every tool fetches it when it opens, so a new tool shows up in all the menus without the others
// being touched. Until it arrives (or when it can't, like offline or on localhost) the menus show
// the last list this browser got, and otherwise the one baked in at the last sync.
const DATA = {"hub":{"path":"FireB1scuit-s-minihobby-toolbox","name":"Fire's Toolbox"},"tools":[{"id":"supports","path":"resin_supports_for_fdm_pipeline","name":"Resin2FDM Support Generator","line":"No Blender or slicer needed","ad":"Resin minis on a filament printer? Stand them on snap-off supports."},{"id":"nameplate","path":"nameplate-forge","name":"Miniature Base Nameplate Generator","line":"Name plates that fit your base","ad":"Every hero deserves their name on the base."},{"id":"pauldron","path":"pauldron-forge","name":"Custom Shoulder Pad Generator","line":"Trims, symbols and textures","ad":"Design a shoulder pad nobody else has."},{"id":"magnets","path":"premagnetted-base","name":"Base Generator with Magnets","line":"Magnet holes exactly where you want","ad":"Bases with the magnet holes already in them."},{"id":"lettering","path":"Deathwatch_Lettering_Tool","name":"Deathwatch Lettering Generator","line":"Raised litany text on any model","ad":"Any model is a Deathwatch model."},{"id":"cards","path":"killteam_nemesis_operative_datacard_maker","name":"Killteam Nemesis Card Generator","line":"Print-ready Nemesis datacards","ad":"Give your biggest model rules of its own."}]};
const LOGOS = {"cards":"<svg aria-hidden=\"true\" xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"ca-a\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".15\" stop-color=\"#ffb04a\"/><stop offset=\".6\" stop-color=\"#ff7a22\"/><stop offset=\"1\" stop-color=\"#dd3f16\"/></linearGradient><linearGradient id=\"ca-b\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".2\" stop-color=\"#fff0c4\"/><stop offset=\"1\" stop-color=\"#ffb13d\"/></linearGradient></defs><g transform=\"translate(32 48) scale(-0.96 .92) translate(-32 -50)\"><path fill=\"url(#ca-a)\" d=\"M9 50C3 38 8 29 13 23c2-3 2-7 1-11 6 3 9 7 10 12C27 18 32 12 30 1c10 6 15 14 14 24 3-2 4-6 4-10 8 8 12 21 7 35z\"/><path fill=\"url(#ca-b)\" d=\"M17 50c-3-8 0-13 4-17 2 3 3 5 3 8 4-5 8-10 7-18 8 6 11 12 10 19 2-1 4-3 4-6 4 5 4 10 2 14z\"/></g><g stroke=\"#0a1428\" stroke-width=\"5\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#b9c8e8\" d=\"m27 17 28 7-8 34-28-7z\"/></g><path fill=\"#b9c8e8\" d=\"m27 17 28 7-8 34-28-7z\"/><g stroke=\"#0a1428\" stroke-width=\"5\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#fbeeda\" d=\"M10 22h31a3 3 0 0 1 3 3v32a3 3 0 0 1-3 3H10a3 3 0 0 1-3-3V25a3 3 0 0 1 3-3z\"/></g><path fill=\"#fbeeda\" d=\"M10 22h31a3 3 0 0 1 3 3v32a3 3 0 0 1-3 3H10a3 3 0 0 1-3-3V25a3 3 0 0 1 3-3z\"/><path fill=\"#1d3568\" d=\"M10 22h31a3 3 0 0 1 3 3v12H7V25a3 3 0 0 1 3-3z\"/><path fill=\"#ff9a3c\" d=\"M31 36c-3-3-1-6 1-8 1 1 1 2 1 3 2-2 2-4 2-6 4 3 5 8 2 11z\"/><path fill=\"none\" stroke=\"#fbeeda\" stroke-width=\"3\" stroke-linecap=\"round\" d=\"M12.500 28h11M12.500 32.500h6\"/><path fill=\"none\" stroke=\"#c0623f\" stroke-width=\"3\" stroke-linecap=\"round\" d=\"M12.500 43h26M12.500 48.500h26M12.500 54h15\"/></svg>","hub":"<svg aria-hidden=\"true\" xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><clipPath id=\"hub-c\"><circle cx=\"32\" cy=\"32\" r=\"28\"/></clipPath></defs><circle cx=\"32\" cy=\"32\" r=\"30.500\" fill=\"#ff8a2e\"/><image href=\"data:image/webp;base64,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\" x=\"4\" y=\"4\" width=\"56\" height=\"56\" clip-path=\"url(#hub-c)\"/><g transform=\"translate(32 34) rotate(45) scale(.92)\"><g stroke=\"#0a1428\" stroke-width=\"6\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#d9894f\" d=\"M-2.600-6h5.200l1.400 26c.2 5-1.500 12-4 15-2.500-3-4.200-10-4-15z\"/><path fill=\"#e8eefb\" d=\"M-4.600-16h9.200l-1.400 11h-6.400z\"/><path fill=\"#5b86e8\" d=\"M-4.600-16c-3-6 1-11 4-20 5 6 8 14 5.200 20z\"/></g><path fill=\"#d9894f\" d=\"M-2.600-6h5.200l1.400 26c.2 5-1.500 12-4 15-2.500-3-4.200-10-4-15z\"/><path fill=\"#e8eefb\" d=\"M-4.600-16h9.200l-1.400 11h-6.400z\"/><path fill=\"#5b86e8\" d=\"M-4.600-16c-3-6 1-11 4-20 5 6 8 14 5.200 20z\"/></g><g transform=\"translate(32 34) rotate(-45) scale(.92)\"><g stroke=\"#0a1428\" stroke-width=\"6\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#e8eefb\" d=\"M-4.500-35C-10-33-12.500-28.500-11-23.500c1 4 3.500 6 7 7.500v33.500a9 9 0 1 0 8 0V-16c3.500-1.500 6-3.500 7-7.500 1.500-5-1-9.500-6.500-11.500v10L0-21.800-4.500-25z\"/></g><path fill=\"#e8eefb\" d=\"M-4.500-35C-10-33-12.500-28.500-11-23.500c1 4 3.500 6 7 7.500v33.500a9 9 0 1 0 8 0V-16c3.500-1.500 6-3.500 7-7.500 1.500-5-1-9.500-6.500-11.500v10L0-21.800-4.500-25z\"/><circle cy=\"25.500\" r=\"4\" fill=\"#0a1428\"/><path fill=\"#b5c4e4\" d=\"M0-13h4v30H0z\"/></g></svg>","lettering":"<svg aria-hidden=\"true\" xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"le-a\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".15\" stop-color=\"#ffb04a\"/><stop offset=\".6\" stop-color=\"#ff7a22\"/><stop offset=\"1\" stop-color=\"#dd3f16\"/></linearGradient><linearGradient id=\"le-b\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".2\" stop-color=\"#fff0c4\"/><stop offset=\"1\" stop-color=\"#ffb13d\"/></linearGradient></defs><g transform=\"translate(32 48) scale(0.96 .92) translate(-32 -50)\"><path fill=\"url(#le-a)\" d=\"M9 50C3 38 8 29 13 23c2-3 2-7 1-11 6 3 9 7 10 12C27 18 32 12 30 1c10 6 15 14 14 24 3-2 4-6 4-10 8 8 12 21 7 35z\"/><path fill=\"url(#le-b)\" d=\"M17 50c-3-8 0-13 4-17 2 3 3 5 3 8 4-5 8-10 7-18 8 6 11 12 10 19 2-1 4-3 4-6 4 5 4 10 2 14z\"/></g><defs><linearGradient id=\"le-s\" x1=\"0\" y1=\"0\" x2=\"1\" y2=\"1\"><stop stop-color=\"#fff\"/><stop offset=\".55\" stop-color=\"#c9d5ec\"/><stop offset=\"1\" stop-color=\"#8ea2cb\"/></linearGradient></defs><g stroke=\"#0a1428\" stroke-width=\"6\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"url(#le-s)\" d=\"M15.2 53.6L21.0 47.5Q21.2 45 21.2 42.8Q21.2 40.5 21.1 38.5L21.1 38.5Q20.7 34.4 18.3 32.0L18.3 32.0Q24.5 31.7 30.2 29.4L30.2 29.4Q24.4 26.5 16.3 26.5L16.3 26.5Q15.9 26.5 15.5 26.5L15.5 26.5L24.2 20Q36.5 21.9 42.4 28.7Q48.4 35.5 48.8 46.6L48.8 46.6L33.2 60Q25.6 56.2 15.2 53.6L15.2 53.6ZM31.5 30.1L31.5 30.1Q30.6 31.6 30.2 33.0Q29.7 34.4 29.7 35.7Q29.7 37.0 29.7 38.9Q29.8 40.9 29.9 42.6Q30.0 44.4 30.8 46.7L30.8 46.7Q30.3 46.6 29.7 46.6L29.7 46.6Q27.0 46.6 24.6 47.7L24.6 47.7Q31.0 52.4 34.5 52.4L34.5 52.4Q36.0 52.4 37.0 51.6L37.0 51.6Q40.0 49.0 40.0 44.3L40.0 44.3Q40.0 40.1 37.8 36.3Q35.6 32.6 31.5 30.1Z\"/></g><path fill=\"url(#le-s)\" d=\"M15.2 53.6L21.0 47.5Q21.2 45 21.2 42.8Q21.2 40.5 21.1 38.5L21.1 38.5Q20.7 34.4 18.3 32.0L18.3 32.0Q24.5 31.7 30.2 29.4L30.2 29.4Q24.4 26.5 16.3 26.5L16.3 26.5Q15.9 26.5 15.5 26.5L15.5 26.5L24.2 20Q36.5 21.9 42.4 28.7Q48.4 35.5 48.8 46.6L48.8 46.6L33.2 60Q25.6 56.2 15.2 53.6L15.2 53.6ZM31.5 30.1L31.5 30.1Q30.6 31.6 30.2 33.0Q29.7 34.4 29.7 35.7Q29.7 37.0 29.7 38.9Q29.8 40.9 29.9 42.6Q30.0 44.4 30.8 46.7L30.8 46.7Q30.3 46.6 29.7 46.6L29.7 46.6Q27.0 46.6 24.6 47.7L24.6 47.7Q31.0 52.4 34.5 52.4L34.5 52.4Q36.0 52.4 37.0 51.6L37.0 51.6Q40.0 49.0 40.0 44.3L40.0 44.3Q40.0 40.1 37.8 36.3Q35.6 32.6 31.5 30.1Z\"/></svg>","magnets":"<svg aria-hidden=\"true\" xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"ma-a\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".15\" stop-color=\"#ffb04a\"/><stop offset=\".6\" stop-color=\"#ff7a22\"/><stop offset=\"1\" stop-color=\"#dd3f16\"/></linearGradient><linearGradient id=\"ma-b\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".2\" stop-color=\"#fff0c4\"/><stop offset=\"1\" stop-color=\"#ffb13d\"/></linearGradient></defs><g transform=\"translate(32 49) scale(0.96 .92) translate(-32 -50)\"><path fill=\"url(#ma-a)\" d=\"M9 50C3 38 8 29 13 23c2-3 2-7 1-11 6 3 9 7 10 12C27 18 32 12 30 1c10 6 15 14 14 24 3-2 4-6 4-10 8 8 12 21 7 35z\"/><path fill=\"url(#ma-b)\" d=\"M17 50c-3-8 0-13 4-17 2 3 3 5 3 8 4-5 8-10 7-18 8 6 11 12 10 19 2-1 4-3 4-6 4 5 4 10 2 14z\"/></g><g stroke=\"#0a1428\" stroke-width=\"5\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#9fb4dc\" d=\"M5 47c0-6 11-10 27-10s27 4 27 10l-3 7c-3 4-12 7-24 7S11 58 8 54z\"/></g><path fill=\"#9fb4dc\" d=\"M5 47c0-6 11-10 27-10s27 4 27 10l-3 7c-3 4-12 7-24 7S11 58 8 54z\"/><ellipse cx=\"32\" cy=\"47\" rx=\"27\" ry=\"10\" fill=\"#33518f\"/><ellipse cx=\"32\" cy=\"47\" rx=\"21\" ry=\"6.800\" fill=\"#1a2f5c\"/><ellipse cx=\"22\" cy=\"47\" rx=\"5\" ry=\"2.500\" fill=\"#eef3ff\"/><ellipse cx=\"42\" cy=\"47\" rx=\"5\" ry=\"2.500\" fill=\"#eef3ff\"/><g stroke=\"#0a1428\" stroke-width=\"5\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#e2401c\" d=\"M16 38V24c0-9 7-16 16-16s16 7 16 16v14h-9V24c0-4-3-7-7-7s-7 3-7 7v14z\"/></g><path fill=\"#e2401c\" d=\"M16 38V24c0-9 7-16 16-16s16 7 16 16v14h-9V24c0-4-3-7-7-7s-7 3-7 7v14z\"/><path fill=\"#f4f7ff\" d=\"M16 31h9v7h-9zM39 31h9v7h-9z\"/><path fill=\"#ff8a5c\" d=\"M19 24c0-7 5-13 13-13 2 0 3 .3 4.500.8C28 12 22 17 22 24v5h-3z\"/></svg>","nameplate":"<svg aria-hidden=\"true\" xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"np-a\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".15\" stop-color=\"#ffb04a\"/><stop offset=\".6\" stop-color=\"#ff7a22\"/><stop offset=\"1\" stop-color=\"#dd3f16\"/></linearGradient><linearGradient id=\"np-b\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".2\" stop-color=\"#fff0c4\"/><stop offset=\"1\" stop-color=\"#ffb13d\"/></linearGradient></defs><g transform=\"translate(32 47.5) scale(0.96 .92) translate(-32 -50)\"><path fill=\"url(#np-a)\" d=\"M9 50C3 38 8 29 13 23c2-3 2-7 1-11 6 3 9 7 10 12C27 18 32 12 30 1c10 6 15 14 14 24 3-2 4-6 4-10 8 8 12 21 7 35z\"/><path fill=\"url(#np-b)\" d=\"M17 50c-3-8 0-13 4-17 2 3 3 5 3 8 4-5 8-10 7-18 8 6 11 12 10 19 2-1 4-3 4-6 4 5 4 10 2 14z\"/></g><g stroke=\"#0a1428\" stroke-width=\"5\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#7a4a30\" d=\"M6 37c0-6 11-10 26-10s26 4 26 10v9c0 7-11 12-26 12S6 53 6 46z\"/></g><path fill=\"#7a4a30\" d=\"M6 37c0-6 11-10 26-10s26 4 26 10v9c0 7-11 12-26 12S6 53 6 46z\"/><ellipse cx=\"32\" cy=\"37\" rx=\"26\" ry=\"10\" fill=\"#b27a52\"/><path fill=\"#8d583a\" d=\"M14 35c5-4 12-5 18-5 4 0 7 .4 10 1-6 1-9 4-14 4s-9-1-14 0z\"/><g stroke=\"#0a1428\" stroke-width=\"4\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#f6dcc0\" d=\"M5 41c8 6 17 8 27 8s19-2 27-8v12c-8 6-17 8-27 8S13 59 5 53z\"/></g><path fill=\"#f6dcc0\" d=\"M5 41c8 6 17 8 27 8s19-2 27-8v12c-8 6-17 8-27 8S13 59 5 53z\"/><path fill=\"none\" stroke=\"#0a1428\" stroke-width=\"3.4\" stroke-linecap=\"round\" d=\"M13 50.500c4 1.700 7 2.600 11 3M29 54h9M43 53.300c3-.5 5.500-1.300 8-2.600\"/></svg>","pauldron":"<svg aria-hidden=\"true\" xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"pa-a\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".15\" stop-color=\"#ffb04a\"/><stop offset=\".6\" stop-color=\"#ff7a22\"/><stop offset=\"1\" stop-color=\"#dd3f16\"/></linearGradient><linearGradient id=\"pa-b\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".2\" stop-color=\"#fff0c4\"/><stop offset=\"1\" stop-color=\"#ffb13d\"/></linearGradient></defs><g transform=\"translate(32 48) scale(-0.96 .92) translate(-32 -50)\"><path fill=\"url(#pa-a)\" d=\"M9 50C3 38 8 29 13 23c2-3 2-7 1-11 6 3 9 7 10 12C27 18 32 12 30 1c10 6 15 14 14 24 3-2 4-6 4-10 8 8 12 21 7 35z\"/><path fill=\"url(#pa-b)\" d=\"M17 50c-3-8 0-13 4-17 2 3 3 5 3 8 4-5 8-10 7-18 8 6 11 12 10 19 2-1 4-3 4-6 4 5 4 10 2 14z\"/></g><g stroke=\"#0a1428\" stroke-width=\"5\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#f6dcc0\" d=\"M9 60V45C9 29 18 18 32 18s23 11 23 27v15z\"/></g><path fill=\"#f6dcc0\" d=\"M9 60V45C9 29 18 18 32 18s23 11 23 27v15z\"/><path fill=\"#2c4b8c\" d=\"M15 52v-7c0-13 7-21 17-21s17 8 17 21v7z\"/><path fill=\"#1d3568\" d=\"M32 24c10 0 17 8 17 21v7H32z\"/><path fill=\"#ff9a3c\" d=\"M25 48c-3-5 0-9 3-12 1 1 2 3 2 4 2-3 4-6 3-10 6 4 9 12 5 18z\"/><path fill=\"#d39a6c\" d=\"M9 55h46v5H9z\"/></svg>","supports":"<svg aria-hidden=\"true\" xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"su-a\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".15\" stop-color=\"#ffb04a\"/><stop offset=\".6\" stop-color=\"#ff7a22\"/><stop offset=\"1\" stop-color=\"#dd3f16\"/></linearGradient><linearGradient id=\"su-b\" x1=\"0\" y1=\"1\" x2=\"0\" y2=\"0\"><stop offset=\".2\" stop-color=\"#fff0c4\"/><stop offset=\"1\" stop-color=\"#ffb13d\"/></linearGradient></defs><g transform=\"translate(32 48) scale(0.96 .92) translate(-32 -50)\"><path fill=\"url(#su-a)\" d=\"M9 50C3 38 8 29 13 23c2-3 2-7 1-11 6 3 9 7 10 12C27 18 32 12 30 1c10 6 15 14 14 24 3-2 4-6 4-10 8 8 12 21 7 35z\"/><path fill=\"url(#su-b)\" d=\"M17 50c-3-8 0-13 4-17 2 3 3 5 3 8 4-5 8-10 7-18 8 6 11 12 10 19 2-1 4-3 4-6 4 5 4 10 2 14z\"/></g><g fill=\"none\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path stroke=\"#0a1428\" stroke-width=\"8\" d=\"M19 34 11 57M32 34v23M45 34l8 23M15 47h34\"/><path stroke=\"#c3d2f2\" stroke-width=\"3.600\" d=\"M19 34 11 57M32 34v23M45 34l8 23M15 47h34\"/></g><g stroke=\"#0a1428\" stroke-width=\"5\" stroke-linejoin=\"round\" stroke-linecap=\"round\"><path fill=\"#f6dcc0\" d=\"M19 13h26l6 9-7 13H20l-7-13z\"/><path fill=\"#c3d2f2\" d=\"M5 56h54v5H5z\"/></g><path fill=\"#f6dcc0\" d=\"M19 13h26l6 9-7 13H20l-7-13z\"/><path fill=\"#c3d2f2\" d=\"M5 56h54v5H5z\"/><path fill=\"#d39a6c\" d=\"M20 35l-7-13h38l-7 13z\"/><path fill=\"#0a1428\" d=\"M21 18h8v6h-8zM35 18h8v6h-8z\"/></svg>"};

// The tools are neighbours: every one is a folder next to this one, so links only step sideways.
const href = (path) => `../${path}/`;
const esc = (s) => s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
export const FEED = 'toolbox.json';
const KEPT = 'fires-toolbox-list';

/** The list as the hub publishes it, checked, or null when it isn't one. */
export function readList(feed) {
  const text = (v) => typeof v === 'string' && v.length > 0 && v.length < 300;
  if (!feed || feed.version !== 1 || !feed.hub || !Array.isArray(feed.tools)) return null;
  const { hub, tools, logos = {} } = feed;
  if (!text(hub.name) || !/^[\w.-]+$/.test(hub.path ?? '')) return null;
  const ok = (t) => t && /^[a-z]+$/.test(t.id ?? '') && /^[\w.-]+$/.test(t.path ?? '') && ['name', 'line', 'ad'].every((k) => text(t[k]));
  if (!tools.length || !tools.every(ok)) return null;
  // the logos go into the page as they are: they come from the hub itself, this only catches a broken file
  if (typeof logos !== 'object' || Object.values(logos).some((l) => typeof l !== 'string' || !l.startsWith('<svg'))) return null;
  return { hub: { path: hub.path, name: hub.name }, tools: tools.map(({ id, path, name, line, ad }) => ({ id, path, name, line, ad })), logos: { ...LOGOS, ...logos } };
}

let list = { hub: DATA.hub, tools: DATA.tools, logos: LOGOS };
/** The list the menus show right now. Changes once when the hub's list arrives. */
export let TOOLBOX = { hub: list.hub, tools: list.tools };
const news = new EventTarget();
const show = (next) => {
  if (JSON.stringify(next) === JSON.stringify(list)) return;
  list = next;
  TOOLBOX = { hub: list.hub, tools: list.tools };
  news.dispatchEvent(new Event('change'));
};
let asked = null;
/**
 * Fetches the hub's list, once per page, and resolves to true when the menus changed. Before that it
 * brings back the list this browser got last time, so a new tool doesn't pop in on every page.
 */
export function refresh() {
  if (asked) return asked;
  try { const kept = readList(JSON.parse(localStorage.getItem(KEPT))); if (kept) show(kept); } catch { /* nothing kept, or storage is off */ }
  const before = list;
  return (asked = (async () => {
    try {
      const res = await fetch(`${href(DATA.hub.path)}${FEED}`, { cache: 'no-cache' });
      const fresh = res.ok ? readList(await res.json()) : null;
      if (fresh) {
        show(fresh);
        try { localStorage.setItem(KEPT, JSON.stringify({ version: 1, ...fresh })); } catch { /* not kept */ }
      }
    } catch { /* offline, or not on GitHub Pages: the list there is stays */ }
    return list !== before;
  })());
}
/** Calls draw now and every time the list changes, while the element is on the page. */
const follow = (el, draw) => {
  // the hub is where the list comes from, so it already has the newest one
  const here = el.getAttribute('current');
  if (here !== null && here !== 'hub') refresh();
  draw();
  news.addEventListener('change', () => el.isConnected && draw());
};

const BASE = `
  :host { --night: #081020; --panel: #101d39; --raise: #1b2c52; --line: #31477a; --cream: #fbeadb; --dim: #b3bfdc; --flame: #ff8f3d;
    font: 500 15px/1.3 Barlow, "Segoe UI", system-ui, sans-serif; color: var(--cream); }
  :host([hidden]) { display: none; }
  * { box-sizing: border-box; }
  a { color: inherit; text-decoration: none; }
  svg { display: block; width: 100%; height: 100%; overflow: visible; }
  button { font: inherit; color: inherit; cursor: pointer; }
  :focus-visible { outline: 3px solid #ffd166; outline-offset: 2px; }
`;

class ToolboxLogo extends HTMLElement {
  connectedCallback() {
    if (this.shadowRoot) return;
    const root = this.attachShadow({ mode: 'open' });
    follow(this, () => { root.innerHTML = `<style>:host{display:inline-block;flex:none;width:36px;height:36px}svg{display:block;width:100%;height:100%;overflow:visible}</style>${list.logos[this.getAttribute('tool')] ?? ''}`; });
  }
}

class ToolboxButton extends HTMLElement {
  connectedCallback() {
    if (this.shadowRoot) return;
    const here = this.getAttribute('current');
    const root = this.attachShadow({ mode: 'open' });
    root.innerHTML = `<style>${BASE}
      :host { display: inline-flex; flex: none; align-items: center; }
      .home { display: block; width: var(--toolbox-size, 44px); height: var(--toolbox-size, 44px); border-radius: 50%; transition: transform .25s cubic-bezier(.3, 1.6, .5, 1); }
      .home:hover, .open .home { transform: rotate(-10deg) scale(1.08); }
      .more { display: grid; place-items: center; width: 22px; height: 36px; margin-left: 1px; padding: 0; border: 0; border-radius: 6px; background: none; }
      .more svg { width: 11px; height: 7px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; transition: transform .2s; }
      .open .more svg { transform: rotate(180deg); }
      .wrap { display: flex; align-items: center; }
      .menu { position: fixed; inset: auto; margin: 0; padding: 12px 0 0; border: 0; background: none; overflow: visible; color: inherit; width: min(660px, calc(100vw - 16px)); max-height: none; perspective: 1100px; }
      .tray { display: grid; grid-template-columns: 1fr 1fr; background: var(--panel); border: 1px solid var(--line); border-top: 0; transform-origin: 50% 0; backface-visibility: hidden; }
      .tray:first-child { display: block; border-top: 1px solid var(--line); border-radius: 12px 12px 0 0; background: var(--raise); }
      .tray:last-child { border-radius: 0 0 12px 12px; box-shadow: 0 26px 50px rgba(2, 5, 14, .65); }
      .tray:not(:first-child) a + a { border-left: 1px solid var(--line); }
      .tray a { display: flex; align-items: center; gap: 13px; padding: 12px 14px; min-width: 0; }
      .tray:last-child a:first-child { border-radius: 0 0 0 11px; } .tray:last-child a:last-child { border-radius: 0 0 11px 0; }
      .tray:last-child a:only-child { grid-column: 1 / -1; border-radius: 0 0 11px 11px; }
      .tray a:hover { background: #28407a; }
      .tray:first-child a { border-radius: 11px 11px 0 0; font-weight: 600; }
      .tray a:focus-visible { outline-offset: -3px; }
      .tray i { flex: none; width: 48px; height: 48px; transition: transform .25s cubic-bezier(.3, 1.6, .5, 1); }
      .tray:first-child i { width: 30px; height: 30px; }
      .tray a:hover i { transform: scale(1.12) rotate(-4deg); }
      .tray b { display: block; font-weight: 600; line-height: 1.2; }
      .tray small { display: block; margin-top: 2px; font-size: 14px; font-weight: 400; color: var(--dim); }
      .tray [aria-current] { background: #0b1530; } .tray [aria-current] small { color: var(--flame); }
      /* folds out one tray at a time, like the box it is named after */
      @keyframes unfold { from { transform: rotateX(-92deg); filter: brightness(.35); } 65% { transform: rotateX(9deg); } to { transform: none; filter: none; } }
      .open .tray { animation: unfold .34s cubic-bezier(.3, .7, .4, 1) both; animation-delay: calc(var(--n) * 75ms); }
      @media (max-width: 560px) { .tray { grid-template-columns: 1fr; } .tray:not(:first-child) a + a { border-left: 0; border-top: 1px solid var(--line); } .tray a { padding: 8px 12px; } .tray i { width: 38px; height: 38px; }
        .tray:last-child a:first-child { border-radius: 0; } .tray:last-child a:last-child { border-radius: 0 0 11px 11px; } }
      @media (prefers-reduced-motion: reduce) { .open .tray { animation: none; } .home, .tray i, .more svg { transition: none; } }
    </style>
    <div class="wrap"><a class="home"></a><button type="button" class="more" aria-expanded="false" aria-label="Show all tools"><svg viewBox="0 0 11 7" aria-hidden="true"><path d="m1 1 4.500 4.500L10 1"/></svg></button>
    <nav class="menu" popover="manual"></nav></div>`;

    const wrap = root.querySelector('.wrap'), menu = root.querySelector('.menu'), more = root.querySelector('.more'), home = root.querySelector('.home');
    if (here === 'hub') home.setAttribute('aria-current', 'page');
    let timer = 0;
    const isOpen = () => wrap.classList.contains('open');
    const place = () => {
      const r = this.getBoundingClientRect();
      menu.style.left = `${Math.max(8, Math.min(r.left - 4, innerWidth - menu.offsetWidth - 8))}px`;
      menu.style.top = `${r.bottom - 4}px`;
    };
    const set = (open) => {
      clearTimeout(timer);
      if (open === isOpen()) return;
      wrap.classList.toggle('open', open);
      more.setAttribute('aria-expanded', String(open));
      if (open) { menu.showPopover?.(); place(); } else menu.hidePopover?.();
    };
    const soon = (open, ms) => { clearTimeout(timer); timer = setTimeout(() => set(open), ms); };
    follow(this, () => {
      const { hub, tools, logos } = list;
      home.href = href(hub.path);
      home.setAttribute('aria-label', `${hub.name}, all tools`);
      home.innerHTML = logos.hub;
      menu.setAttribute('aria-label', hub.name);
      menu.innerHTML = `<div class="tray" style="--n:0"><a href="${href(hub.path)}"><i>${logos.hub}</i>${esc(hub.name)}: see everything in the box</a></div>${tools.flatMap((_, n) => (n % 2 ? [] : [n])).map((n) => `<div class="tray" style="--n:${n / 2 + 1}">${tools.slice(n, n + 2).map((t) => `<a href="${href(t.path)}"${t.id === here ? ' aria-current="page"' : ''}><i>${logos[t.id] ?? ''}</i><span><b>${esc(t.name)}</b><small>${t.id === here ? 'You are here' : esc(t.line)}</small></span></a>`).join('')}</div>`).join('')}`;
      if (isOpen()) place();
    });
    wrap.addEventListener('pointerenter', (e) => e.pointerType === 'mouse' && soon(true, 70));
    wrap.addEventListener('pointerleave', (e) => e.pointerType === 'mouse' && soon(false, 260));
    more.addEventListener('click', () => { const open = more.getAttribute('aria-expanded') !== 'true'; set(open); });
    root.addEventListener('focusout', (e) => { if (isOpen() && !root.contains(e.relatedTarget) && !wrap.matches(':hover')) soon(false, 60); });
    // Escape shuts the menu and nothing else in the tool
    root.addEventListener('keydown', (e) => { if (e.key === 'Escape' && isOpen()) { e.stopPropagation(); set(false); more.focus(); } });
    addEventListener('pointerdown', (e) => { if (isOpen() && !e.composedPath().includes(this)) set(false); }, true);
    addEventListener('resize', () => isOpen() && place());
  }
}

class ToolboxBanner extends HTMLElement {
  connectedCallback() {
    if (this.shadowRoot) return;
    const here = this.getAttribute('current');
    const ads = (copy) => {
      const { tools, logos } = list, at = tools.findIndex((t) => t.id === here);
      const rest = [...tools.slice(at + 1), ...tools.slice(0, Math.max(at, 0))]; // starts with the next tool along
      return `<ul${copy ? ' aria-hidden="true"' : ''}>${rest.map((t) => `<li><a href="${href(t.path)}"${copy ? ' tabindex="-1"' : ''}><i>${logos[t.id] ?? ''}</i><b>${esc(t.name)}</b><span>${esc(t.ad)}</span></a></li>`).join('')}</ul>`;
    };
    const root = this.attachShadow({ mode: 'open' });
    root.innerHTML = `<style>${BASE}
      :host { display: block; position: relative; height: 34px; overflow: hidden; background: linear-gradient(90deg, #2a0f0a, #7c2a12 22%, #a63d14 50%, #7c2a12 78%, #2a0f0a); }
      .run { display: flex; width: max-content; height: 100%; }
      .run.on { animation: run var(--time, 90s) linear infinite; }
      .run:hover, .run:focus-within, .still .run { animation-play-state: paused; }
      @keyframes run { to { transform: translateX(-50%); } }
      ul { display: flex; margin: 0; padding: 0; list-style: none; }
      a { display: flex; align-items: center; gap: 9px; height: 34px; padding: 0 30px; white-space: nowrap; }
      a:hover { background: rgba(8, 16, 32, .5); } a:focus-visible { outline-offset: -3px; }
      a:hover b { text-decoration: underline; text-underline-offset: 3px; }
      i { width: 26px; height: 26px; } b { font-weight: 600; color: #fff; } span { color: #ffe1c7; }
      .stop { position: absolute; right: 0; top: 0; width: 38px; height: 34px; padding: 0 0 0 8px; border: 0; display: grid; place-items: center; background: linear-gradient(90deg, transparent, #2a0f0a 35%); }
      .stop svg { width: 12px; height: 12px; fill: currentColor; opacity: .75; } .stop:hover svg { opacity: 1; } .stop:focus-visible { outline-offset: -3px; }
      .still .pause, div:not(.still) > .stop .play { display: none; }
      @media (prefers-reduced-motion: reduce) { .run.on { animation: none; } .box { height: 100%; overflow-x: auto; scrollbar-width: none; } .stop, ul[aria-hidden] { display: none; } }
    </style>
    <div class="box" role="region"><div class="run"></div><button type="button" class="stop"><svg viewBox="0 0 12 12" aria-hidden="true"><path class="pause" d="M2 1h3v10H2zM7 1h3v10H7z"/><path class="play" d="M2 .5 11 6l-9 5.500z"/></svg></button></div>`;
    const box = root.querySelector('.box'), run = root.querySelector('.run'), stop = root.querySelector('.stop');
    const KEY = 'fires-toolbox-banner';
    const still = (on) => { box.classList.toggle('still', on); stop.setAttribute('aria-label', on ? 'Start the scrolling' : 'Stop the scrolling'); stop.title = stop.getAttribute('aria-label'); };
    let paused = false;
    try { paused = localStorage.getItem(KEY) === 'still'; } catch { /* storage is off: it just starts moving */ }
    still(paused);
    stop.addEventListener('click', () => { paused = !paused; still(paused); try { if (paused) localStorage.setItem(KEY, 'still'); else localStorage.removeItem(KEY); } catch { /* not remembered */ } });
    // the same reading speed however long the row is
    const pace = () => { run.style.setProperty('--time', `${Math.max(20, run.scrollWidth / 2 / 42)}s`); run.classList.add('on'); };
    follow(this, () => {
      box.setAttribute('aria-label', `Other tools in ${list.hub.name}`);
      run.innerHTML = ads(false) + ads(true);
      if (run.classList.contains('on')) pace();
    });
    requestAnimationFrame(pace);
    document.fonts?.ready.then(pace);
  }
}

for (const [name, part] of [['toolbox-logo', ToolboxLogo], ['toolbox-button', ToolboxButton], ['toolbox-banner', ToolboxBanner]]) if (!customElements.get(name)) customElements.define(name, part);
