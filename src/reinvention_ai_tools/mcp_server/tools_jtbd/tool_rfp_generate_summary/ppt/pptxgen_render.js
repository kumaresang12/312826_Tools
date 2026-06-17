/**
 * PptxGenJS renderer for generate_summary tool.
 *
 * Usage: node pptxgen_render.js <input.json> <output.pptx>
 *
 * LAYOUT_16x9 dimensions: 10.0" width × 5.625" height
 */

const fs = require("fs");
const path = require("path");
const cp = require("child_process");

function loadPptxgen() {
  try {
    return require("pptxgenjs");
  } catch (_) {
    try {
      const npmRoot = cp.execSync("npm root -g", { stdio: ["ignore", "pipe", "ignore"] }).toString().trim();
      return require(path.join(npmRoot, "pptxgenjs"));
    } catch (err) {
      throw new Error(`Unable to load pptxgenjs from local or global npm install: ${err.message}`);
    }
  }
}

const pptxgen = loadPptxgen();

// ─── Constants ───────────────────────────────────────────────────────────────
const SLIDE_W = 10.0;
const SLIDE_H = 5.625;
const MARGIN = 0.4;
const CONTENT_W = SLIDE_W - 2 * MARGIN; // 9.2"
const CONTENT_TOP = 1.0;
const CONTENT_H = SLIDE_H - CONTENT_TOP - 0.25; // 4.375"

// ─── Argument Parsing ────────────────────────────────────────────────────────
const args = process.argv.slice(2);
if (args.length < 2) {
  console.error("Usage: node pptxgen_render.js <input.json> <output.pptx>");
  process.exit(1);
}

const inputPath = args[0];
const outputPath = args[1];

let synthesis;
try {
  synthesis = JSON.parse(fs.readFileSync(inputPath, "utf-8"));
} catch (e) {
  console.error(`Failed to read input JSON: ${e.message}`);
  process.exit(1);
}

// ─── Color Utilities ─────────────────────────────────────────────────────────
const HEX6 = /^[0-9a-fA-F]{6}$/;
const HEX3 = /^[0-9a-fA-F]{3}$/;

function toHex(value, fallback = "FFFFFF") {
  if (value === null || value === undefined) return fallback;
  let candidate = value;
  if (typeof candidate === "object") {
    candidate = candidate.color != null ? candidate.color : fallback;
  }
  const raw = String(candidate).trim().replace(/^#/, "");
  if (!raw) return fallback;
  if (HEX6.test(raw)) return raw.toUpperCase();
  if (HEX3.test(raw)) return raw.split("").map((c) => c + c).join("").toUpperCase();
  return fallback;
}

// ─── Palette (Accenture-aligned executive) ───────────────────────────────────
const defaultPalette = {
  primary: "A100FF",   // Accenture Purple
  secondary: "002060", // Deep Navy
  accent: "7B2FFF",    // Purple variant
  bg: "F5F0FA",       // Light lavender
  text_dark: "1A1A2E", // Near-black
  text_light: "FFFFFF",
};

function resolvePalette(pal) {
  if (!pal) return { ...defaultPalette };
  const out = { ...defaultPalette };
  for (const k of Object.keys(defaultPalette)) {
    if (pal[k]) out[k] = toHex(pal[k], out[k]);
  }
  return out;
}

const palette = resolvePalette(synthesis.palette);

// ─── Utility ─────────────────────────────────────────────────────────────────
function coerceLines(value) {
  if (Array.isArray(value)) return value.map((v) => String(v || "").trim()).filter(Boolean);
  if (typeof value === "string") return value.split(/\r?\n|•|\u2022/).map((v) => v.trim()).filter(Boolean);
  return [];
}

function makeShadow() {
  return { type: "outer", blur: 6, offset: 3, color: "000000", opacity: 0.18, angle: 135 };
}

// Bevel simulation: creates a lighter-tint line border to simulate raised 3D edge
function bevelLine(baseColor) {
  // Lighten the base color by mixing with white (simulate top-left bevel highlight)
  return { color: lightenColor(baseColor, 0.35), pt: 1.5 };
}

function lightenColor(hex, factor) {
  hex = hex.replace('#', '');
  const r = Math.min(255, Math.round(parseInt(hex.substring(0, 2), 16) * (1 - factor) + 255 * factor));
  const g = Math.min(255, Math.round(parseInt(hex.substring(2, 4), 16) * (1 - factor) + 255 * factor));
  const b = Math.min(255, Math.round(parseInt(hex.substring(4, 6), 16) * (1 - factor) + 255 * factor));
  return r.toString(16).padStart(2, '0') + g.toString(16).padStart(2, '0') + b.toString(16).padStart(2, '0');
}

function darkenColor(hex, factor) {
  hex = hex.replace('#', '');
  const r = Math.max(0, Math.round(parseInt(hex.substring(0, 2), 16) * (1 - factor)));
  const g = Math.max(0, Math.round(parseInt(hex.substring(2, 4), 16) * (1 - factor)));
  const b = Math.max(0, Math.round(parseInt(hex.substring(4, 6), 16) * (1 - factor)));
  return r.toString(16).padStart(2, '0') + g.toString(16).padStart(2, '0') + b.toString(16).padStart(2, '0');
}

// Gradient fill to simulate bevel/3D raised effect (lighter top-left to darker bottom-right)
function bevelGradientFill(baseColor) {
  return {
    type: "gradient",
    color1: lightenColor(baseColor, 0.15),
    color2: darkenColor(baseColor, 0.12),
    angle: 135,
  };
}

// ─── Inferred text handling ──────────────────────────────────────────────────
const INFERRED_TAG = "<inferred>";
const INFERRED_FOOTNOTE = "* Indicates information inferred from provided data.";

function processInferred(lines) {
  let hasInferred = false;
  const processed = [];
  for (const line of lines) {
    let text = String(line || "").trim();
    if (!text) continue;
    const idx = text.toLowerCase().indexOf(INFERRED_TAG);
    if (idx >= 0) {
      hasInferred = true;
      text = (text.substring(0, idx) + text.substring(idx + INFERRED_TAG.length)).trim();
      text = "* " + text;
    }
    processed.push(text);
  }
  return { lines: processed, hasInferred };
}

function addInferredFootnote(slide) {
  slide.addText(INFERRED_FOOTNOTE, {
    x: SLIDE_W - 4.5, y: SLIDE_H - 0.3, w: 4.2, h: 0.25,
    fontSize: 7, italic: true, color: "6B7280",
    align: "right", valign: "bottom",
  });
}

// ─── Presentation Setup ──────────────────────────────────────────────────────
const pres = new pptxgen();
pres.layout = "LAYOUT_16x9";
pres.author = "Reinvention AI Tools";
pres.title = synthesis.deck_title || "Presentation";

// ─── Template Metadata ───────────────────────────────────────────────────────
const templateMeta = synthesis.template_metadata || null;
let masterName = null;

if (templateMeta) {
  const tc = templateMeta.colors || {};
  if (tc.primary) palette.primary = toHex(tc.primary, palette.primary);
  if (tc.secondary) palette.secondary = toHex(tc.secondary, palette.secondary);
  if (tc.accent) palette.accent = toHex(tc.accent, palette.accent);
  if (tc.bg_light) palette.bg = toHex(tc.bg_light, palette.bg);
  if (tc.text_dark) palette.text_dark = toHex(tc.text_dark, palette.text_dark);

  if (templateMeta.fonts) {
    if (templateMeta.fonts.heading) pres.theme = { headFontFace: templateMeta.fonts.heading };
    if (templateMeta.fonts.body) pres.theme = { ...(pres.theme || {}), bodyFontFace: templateMeta.fonts.body };
  }

  const masterDef = { title: "BRANDED_MASTER" };
  const bgContent = templateMeta.backgrounds?.content;
  if (bgContent && bgContent.type === "solid" && bgContent.color) {
    masterDef.background = { color: toHex(bgContent.color, palette.bg) };
  }

  const logos = templateMeta.logos || [];
  if (logos.length > 0) {
    const logo = logos[0];
    masterDef.objects = [{ image: {
      data: `data:${logo.content_type || "image/png"};base64,${logo.data}`,
      x: logo.x || 0.2, y: logo.y || 0.1, w: logo.w || 1.0, h: logo.h || 0.5,
    }}];
  }

  try {
    pres.defineSlideMaster(masterDef);
    masterName = "BRANDED_MASTER";
  } catch (e) {
    masterName = null;
  }
}

// ─── Background Helpers ──────────────────────────────────────────────────────
function applyBg(slide, variant = "content") {
  if (variant === "title") {
    slide.background = { color: palette.secondary };
    return;
  }
  if (variant === "partition") {
    slide.background = { color: palette.secondary };
    return;
  }
  // Content: light branded background
  slide.background = { color: palette.bg };
}

// Thin accent line at top of content slides
function addTopAccent(slide) {
  slide.addShape(pres.shapes.RECTANGLE, {
    x: 0, y: 0, w: SLIDE_W, h: 0.04,
    fill: { color: palette.primary },
    line: { type: "none" },
  });
}

// ─── Slide Builders ──────────────────────────────────────────────────────────

function addTitleSlide(title, subtitle) {
  const slide = pres.addSlide(masterName ? { masterName } : undefined);
  applyBg(slide, "title");

  // Decorative accent band at bottom
  slide.addShape(pres.shapes.RECTANGLE, {
    x: 0, y: SLIDE_H - 1.2, w: SLIDE_W, h: 1.2,
    fill: { color: palette.primary, transparency: 40 },
    line: { type: "none" },
  });

  slide.addText(title || "Presentation", {
    x: 0.8, y: 1.2, w: 8.4, h: 1.6,
    fontSize: 36, bold: true, color: palette.text_light,
    align: "left", valign: "middle",
    shadow: makeShadow(),
  });

  if (subtitle) {
    slide.addText(subtitle, {
      x: 0.8, y: 3.0, w: 8.4, h: 0.7,
      fontSize: 18, color: palette.text_light,
      align: "left", valign: "top",
    });
  }
}

function addPartitionSlide(header) {
  const slide = pres.addSlide(masterName ? { masterName } : undefined);
  applyBg(slide, "partition");

  // Left accent stripe
  slide.addShape(pres.shapes.RECTANGLE, {
    x: 0, y: 0, w: 0.15, h: SLIDE_H,
    fill: { color: palette.primary },
    line: { type: "none" },
  });

  slide.addText(header || "Section", {
    x: 0.6, y: 1.5, w: 8.5, h: 2.5,
    fontSize: 32, bold: true, color: palette.text_light,
    align: "left", valign: "middle",
    shadow: makeShadow(),
  });
}

function addBulletSlide(header, bullets) {
  const slide = pres.addSlide(masterName ? { masterName } : undefined);
  applyBg(slide, "content");
  addTopAccent(slide);

  // Header
  slide.addText(header || "Slide", {
    x: MARGIN, y: 0.15, w: CONTENT_W, h: 0.65,
    fontSize: 22, bold: true, color: palette.secondary,
  });

  // Accent underline
  slide.addShape(pres.shapes.RECTANGLE, {
    x: MARGIN, y: 0.78, w: 1.8, h: 0.035,
    fill: { color: palette.primary },
    line: { type: "none" },
  });

  // Process inferred markers
  const { lines, hasInferred } = processInferred(bullets || []);
  const cleanBullets = lines.slice(0, 7).map((b) => ({
    text: b, options: { bullet: true, breakLine: true },
  }));

  if (cleanBullets.length > 0) {
    // White card background with shadow for all bullet slides (including TOC)
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
      x: MARGIN - 0.05, y: 0.9, w: CONTENT_W + 0.1, h: CONTENT_H + 0.1,
      fill: { color: "FFFFFF" },
      line: { color: "CBD5E1", pt: 1.2 },
      rectRadius: 0.04,
      shadow: makeShadow(),
    });
    slide.addText(cleanBullets, {
      x: MARGIN + 0.1, y: CONTENT_TOP, w: CONTENT_W - 0.2, h: CONTENT_H - 0.1,
      fontSize: 15, color: palette.text_dark,
      valign: "top",
      paraSpaceAfter: 8,
    });
  }

  if (hasInferred) addInferredFootnote(slide);
}

function addTwoColumnSlide(header, columns) {
  const slide = pres.addSlide(masterName ? { masterName } : undefined);
  applyBg(slide, "content");
  addTopAccent(slide);

  slide.addText(header || "Comparison", {
    x: MARGIN, y: 0.15, w: CONTENT_W, h: 0.65,
    fontSize: 22, bold: true, color: palette.secondary,
  });

  const cols = (columns || []).filter((c) => c && typeof c === "object").slice(0, 3);
  const numCols = Math.max(2, cols.length);
  const gap = 0.2;
  const colW = (CONTENT_W - gap * (numCols - 1)) / numCols;
  const colTop = CONTENT_TOP;
  const colH = CONTENT_H;
  const colColors = [palette.primary, palette.accent, "8B5CF6"];

  let hasInferred = false;

  cols.forEach((col, idx) => {
    const left = MARGIN + idx * (colW + gap);
    const colHeader = col.col_header || col.title || `Column ${idx + 1}`;
    const { lines: colBullets, hasInferred: inf } = processInferred(coerceLines(col.bullets).slice(0, 5));
    if (inf) hasInferred = true;

    // Column card with shadow + bevel edge
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
      x: left, y: colTop, w: colW, h: colH,
      fill: { color: "FFFFFF" },
      line: { color: colColors[idx % colColors.length], pt: 1.5 },
      rectRadius: 0.04,
      shadow: makeShadow(),
    });

    // Column header bar
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
      x: left + 0.08, y: colTop + 0.08, w: colW - 0.16, h: 0.45,
      fill: { color: colColors[idx % colColors.length] },
      rectRadius: 0.03,
    });
    slide.addText(colHeader, {
      x: left + 0.12, y: colTop + 0.1, w: colW - 0.24, h: 0.42,
      fontSize: 12, bold: true, color: palette.text_light,
      align: "center", valign: "middle",
    });

    // Column bullets
    if (colBullets.length > 0) {
      const items = colBullets.map((b) => ({
        text: b, options: { bullet: true, breakLine: true },
      }));
      slide.addText(items, {
        x: left + 0.12, y: colTop + 0.6, w: colW - 0.24, h: colH - 0.75,
        fontSize: 11, color: palette.text_dark,
        valign: "top", paraSpaceAfter: 5,
      });
    }
  });

  if (hasInferred) addInferredFootnote(slide);
}

function addTableSlide(header, headers, rows) {
  const slide = pres.addSlide(masterName ? { masterName } : undefined);
  applyBg(slide, "content");
  addTopAccent(slide);

  slide.addText(header || "Table", {
    x: MARGIN, y: 0.15, w: CONTENT_W, h: 0.65,
    fontSize: 22, bold: true, color: palette.secondary,
  });

  const cleanHeaders = (headers || []).slice(0, 6);
  const cleanRows = (rows || []).slice(0, 10).map((r) =>
    (Array.isArray(r) ? r : []).slice(0, 6).map((c) => String(c || ""))
  );

  if (cleanHeaders.length === 0 && cleanRows.length === 0) return;

  const tableData = [cleanHeaders, ...cleanRows];
  const colCount = Math.max(cleanHeaders.length, cleanRows[0]?.length || 2);
  const tableH = Math.min(CONTENT_H, 0.4 + cleanRows.length * 0.38);

  // Build table rows with explicit per-cell styling for better visual distinction
  const styledRows = tableData.map((row, rowIdx) => {
    return row.map((cell) => {
      const cellOpts = {};
      if (rowIdx === 0) {
        // Header row: bold white text on dark branded background
        cellOpts.bold = true;
        cellOpts.color = palette.text_light;
        cellOpts.fill = { color: palette.secondary };
        cellOpts.fontSize = 11;
      } else if (rowIdx % 2 === 0) {
        // Even rows: light blue-gray tint
        cellOpts.fill = { color: "EEF2F7" };
        cellOpts.color = palette.text_dark;
        cellOpts.fontSize = 10;
      } else {
        // Odd rows: white
        cellOpts.fill = { color: "FFFFFF" };
        cellOpts.color = palette.text_dark;
        cellOpts.fontSize = 10;
      }
      return { text: String(cell || ""), options: cellOpts };
    });
  });

  slide.addTable(styledRows, {
    x: MARGIN, y: CONTENT_TOP, w: CONTENT_W, h: tableH,
    border: { type: "solid", pt: 0.5, color: "CBD5E1" },
    colW: Array(colCount).fill(CONTENT_W / colCount),
    autoPage: false,
    rowH: [0.44, ...Array(cleanRows.length).fill(0.38)],
    shadow: makeShadow(),
    margin: [5, 8, 5, 8],
  });
}

function addChartSlide(header, chartType, chartData) {
  const slide = pres.addSlide(masterName ? { masterName } : undefined);
  applyBg(slide, "content");
  addTopAccent(slide);

  slide.addText(header || "Chart", {
    x: MARGIN, y: 0.15, w: CONTENT_W, h: 0.65,
    fontSize: 22, bold: true, color: palette.secondary,
  });

  const categories = (chartData.categories || []).slice(0, 20);
  const series = (chartData.series || []).slice(0, 6);

  if (categories.length === 0 || series.length === 0) {
    slide.addText("[Chart: insufficient data]", {
      x: 1, y: 2, w: 8, h: 2,
      fontSize: 16, color: "94A3B8", align: "center", valign: "middle",
    });
    return;
  }

  // White background card for chart area (readability + depth)
  slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
    x: MARGIN - 0.08, y: CONTENT_TOP - 0.08, w: CONTENT_W + 0.16, h: CONTENT_H + 0.16,
    fill: { color: "FFFFFF" },
    line: { color: "E2E8F0", pt: 0.75 },
    rectRadius: 0.05,
    shadow: makeShadow(),
  });

  // Extended color palette for per-element coloring (3+ bars/elements)
  const extendedColors = [
    palette.primary, palette.accent, palette.secondary,
    "C084FC", "6D28D9", "9333EA", "4F46E5", "7C3AED",
    "A855F7", "8B5CF6", "6366F1", "818CF8",
  ];

  // Generate per-category colors when we have a single series with 3+ categories
  function getPerElementColors(numElements) {
    const colors = [];
    for (let i = 0; i < numElements; i++) {
      colors.push(extendedColors[i % extendedColors.length]);
    }
    return colors;
  }

  const ct = (chartType || "bar").toLowerCase();

  // Chart shadow for depth (Bottom Right style)
  const chartShadow = { type: "outer", blur: 6, offset: 3, color: "000000", opacity: 0.15, angle: 135 };

  const chartSeries = series.map((s) => ({
    name: s.name || "Series",
    labels: categories.map(String),
    values: (s.values || []).slice(0, categories.length).map((v) => {
      const n = parseFloat(v);
      return isNaN(n) ? 0 : n;
    }),
  }));

  // ─── Funnel Chart (shape-based infographic) ─────────────────────────────
  if (ct === "funnel") {
    const vals = chartSeries[0]?.values || [];
    const maxVal = Math.max(...vals, 1);
    const count = Math.min(categories.length, 8);
    const funnelH = CONTENT_H - 0.3;
    const stepH = funnelH / count;
    const maxW = CONTENT_W * 0.8;

    for (let i = 0; i < count; i++) {
      const ratio = vals[i] / maxVal;
      const barW = Math.max(maxW * ratio, 1.2);
      const left = MARGIN + (CONTENT_W - barW) / 2;
      const top = CONTENT_TOP + i * stepH + 0.05;
      const color = extendedColors[i % extendedColors.length];

      slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
        x: left, y: top, w: barW, h: stepH - 0.1,
        fill: { color: color },
        line: { color: lightenColor(color, 0.4), pt: 1.5 },
        rectRadius: 0.04,
        shadow: chartShadow,
      });

      // Label and value
      const label = `${categories[i]}: ${vals[i]}`;
      slide.addText(label, {
        x: left, y: top, w: barW, h: stepH - 0.1,
        fontSize: 11, bold: true, color: "FFFFFF",
        align: "center", valign: "middle",
      });
    }
    return;
  }

  // ─── Combo Chart (Bar + Line overlay) ───────────────────────────────────
  if (ct === "combo" && series.length >= 2) {
    // First series as bar, remaining as line
    const barSeries = [chartSeries[0]];
    const lineSeries = chartSeries.slice(1);

    try {
      const chartTypes = [
        { type: pres.charts.BAR, data: barSeries, options: { chartColors: [palette.primary] } },
        { type: pres.charts.LINE, data: lineSeries, options: {
          chartColors: [palette.accent, extendedColors[3]],
          lineSize: 3,
        }},
      ];

      slide.addChart(chartTypes, {
        x: MARGIN, y: CONTENT_TOP, w: CONTENT_W, h: CONTENT_H,
        showTitle: false,
        showValue: true,
        showLegend: true,
        legendPos: "b",
        catAxisLabelColor: palette.text_dark,
        valAxisLabelColor: palette.text_dark,
        catAxisLabelFontSize: 9,
        valAxisLabelFontSize: 9,
      });
      return;
    } catch (_) {
      // Fallback to regular bar chart if combo fails
    }
  }

  // ─── Standard chart types ───────────────────────────────────────────────
  let pptxChartType = pres.charts.BAR;
  if (ct === "area") pptxChartType = pres.charts.AREA;
  else if (ct === "pie") pptxChartType = pres.charts.PIE;
  else if (ct === "doughnut" || ct === "donut") pptxChartType = pres.charts.DOUGHNUT;
  else if (ct === "line") pptxChartType = pres.charts.AREA; // Prefer area over line for visual weight
  else if (ct === "radar" || ct === "spider") pptxChartType = pres.charts.RADAR;
  else if (ct === "scatter" || ct === "xy") pptxChartType = pres.charts.SCATTER;
  else if (ct === "bubble") pptxChartType = pres.charts.BUBBLE;
  else if (ct.includes("stacked")) pptxChartType = pres.charts.BAR_STACKED;

  // Determine colors: use per-element colors for single-series with 3+ categories
  let chartColors;
  if (series.length === 1 && categories.length >= 3) {
    chartColors = getPerElementColors(categories.length);
  } else if (series.length >= 3) {
    chartColors = getPerElementColors(series.length);
  } else {
    chartColors = [palette.primary, palette.accent, palette.secondary, "C084FC"];
  }

  const chartOpts = {
    x: MARGIN, y: CONTENT_TOP, w: CONTENT_W, h: CONTENT_H,
    showTitle: false,
    showValue: true,
    showLegend: series.length > 1,
    legendPos: "b",
    catAxisLabelColor: palette.text_dark,
    valAxisLabelColor: palette.text_dark,
    chartColors: chartColors,
    catAxisLabelFontSize: 9,
    valAxisLabelFontSize: 9,
    // 3D bevel effect on individual bars (not chart area)
    bar3d: (ct === "bar" || ct === "column_clustered") ? true : undefined,
  };

  // Pie/Doughnut: shadow applies to the circular shape (not a surrounding box)
  if (ct === "pie" || ct === "doughnut" || ct === "donut") {
    chartOpts.shadow = chartShadow;
    chartOpts.showPercent = true;
    chartOpts.showValue = false;
    chartOpts.dataLabelColor = palette.text_dark;
    chartOpts.dataLabelFontSize = 12;
    // Per-slice colors for pie/doughnut
    chartOpts.chartColors = getPerElementColors(categories.length);
  }

  // Radar specific
  if (ct === "radar" || ct === "spider") {
    chartOpts.radarStyle = "pointed";
    chartOpts.catAxisLabelFontSize = 8;
  }

  // Line specific
  if (ct === "line") {
    chartOpts.lineSize = 3;
    chartOpts.lineSmooth = true;
    chartOpts.showMarker = true;
    chartOpts.markerSize = 6;
  }

  // Area specific
  if (ct === "area") {
    chartOpts.opacity = 70;
  }

  // Stacked bar - show legend always
  if (ct.includes("stacked")) {
    chartOpts.showLegend = true;
    chartOpts.barGrouping = ct.includes("100") ? "percentStacked" : "stacked";
  }

  slide.addChart(pptxChartType, chartSeries, chartOpts);
}

function addSmartArtSlide(header, items, diagramType) {
  const slide = pres.addSlide(masterName ? { masterName } : undefined);
  applyBg(slide, "content");
  addTopAccent(slide);

  slide.addText(header || "Process", {
    x: MARGIN, y: 0.15, w: CONTENT_W, h: 0.65,
    fontSize: 22, bold: true, color: palette.secondary,
  });

  const cleanItems = (items || []).filter((i) => i && String(i).trim()).slice(0, 6);
  if (cleanItems.length === 0) return;

  const dt = (diagramType || "process").toLowerCase();
  // Purple-family colors only for brand consistency
  const colors = [palette.primary, palette.accent, palette.secondary, "6D28D9", "C084FC", "9333EA"];

  if (dt === "process" || dt === "cycle") {
    // Horizontal flow - compact shapes, text-proportional
    const count = cleanItems.length;
    const gap = 0.12;
    const boxW = (CONTENT_W - gap * (count - 1)) / count;
    const boxH = Math.min(1.6, CONTENT_H - 0.8); // Smaller height for tighter look
    const top = CONTENT_TOP + 0.5;

    cleanItems.forEach((item, idx) => {
      const left = MARGIN + idx * (boxW + gap);
      const baseColor = colors[idx % colors.length];

      // Solid colored shape with shadow
      slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
        x: left, y: top, w: boxW, h: boxH,
        fill: { color: baseColor },
        line: { color: lightenColor(baseColor, 0.4), pt: 1.5 },
        rectRadius: 0.05,
        shadow: makeShadow(),
      });

      // Step number circle (white on purple)
      slide.addShape(pres.shapes.OVAL, {
        x: left + boxW / 2 - 0.14, y: top + 0.12, w: 0.28, h: 0.28,
        fill: { color: "FFFFFF" },
        line: { type: "none" },
      });
      slide.addText(String(idx + 1), {
        x: left + boxW / 2 - 0.14, y: top + 0.12, w: 0.28, h: 0.28,
        fontSize: 10, bold: true, color: colors[idx % colors.length],
        align: "center", valign: "middle",
      });

      // Text - white on colored shape for clear contrast
      const textStr = String(item).trim();
      const displayText = textStr.length > 70 ? textStr.substring(0, 67) + "..." : textStr;
      slide.addText(displayText, {
        x: left + 0.1, y: top + 0.45, w: boxW - 0.2, h: boxH - 0.55,
        fontSize: 10, color: palette.text_light, bold: false,
        align: "center", valign: "middle",
        wrap: true,
      });

      // Arrow
      if (idx < count - 1) {
        slide.addText("›", {
          x: left + boxW - 0.05, y: top + boxH / 2 - 0.2, w: 0.18, h: 0.4,
          fontSize: 18, bold: true, color: palette.primary,
          align: "center", valign: "middle",
        });
      }
    });

  } else if (dt === "pyramid" || dt === "hierarchy") {
    // Stacked cards - compact hierarchy view
    const count = cleanItems.length;
    const cardH = Math.min(0.7, (CONTENT_H - 0.2) / count - 0.06);
    const cardW = CONTENT_W * 0.75;

    cleanItems.forEach((item, idx) => {
      const y = CONTENT_TOP + idx * (cardH + 0.06);
      const left = MARGIN + (CONTENT_W - cardW) / 2;
      const baseColor = colors[idx % colors.length];

      // Solid colored card with shadow
      slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
        x: left, y: y, w: cardW, h: cardH,
        fill: { color: baseColor },
        line: { color: lightenColor(baseColor, 0.4), pt: 1.5 },
        rectRadius: 0.04,
        shadow: makeShadow(),
      });

      // Number badge
      slide.addShape(pres.shapes.OVAL, {
        x: left + 0.12, y: y + (cardH - 0.26) / 2, w: 0.26, h: 0.26,
        fill: { color: "FFFFFF" },
        line: { type: "none" },
      });
      slide.addText(String(idx + 1), {
        x: left + 0.12, y: y + (cardH - 0.26) / 2, w: 0.26, h: 0.26,
        fontSize: 10, bold: true, color: colors[idx % colors.length],
        align: "center", valign: "middle",
      });

      // Text - white on colored shape
      const labelText = String(item).trim();
      const displayLabel = labelText.length > 80 ? labelText.substring(0, 77) + "..." : labelText;
      slide.addText(displayLabel, {
        x: left + 0.5, y: y + 0.04, w: cardW - 0.65, h: cardH - 0.08,
        fontSize: 11, color: palette.text_light,
        valign: "middle",
      });
    });

  } else {
    // Matrix grid - compact, solid-fill cards with white text
    const numCols = cleanItems.length <= 4 ? 2 : 3;
    const numRows = Math.ceil(cleanItems.length / numCols);
    const gap = 0.15;
    const boxW = (CONTENT_W - gap * (numCols - 1)) / numCols;
    const boxH = Math.min(1.5, (CONTENT_H - gap * (numRows - 1)) / numRows);
    const top = CONTENT_TOP;

    cleanItems.forEach((item, idx) => {
      const row = Math.floor(idx / numCols);
      const col = idx % numCols;
      const left = MARGIN + col * (boxW + gap);
      const y = top + row * (boxH + gap);
      const baseColor = colors[idx % colors.length];

      // Solid colored card with shadow
      slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
        x: left, y: y, w: boxW, h: boxH,
        fill: { color: baseColor },
        line: { color: lightenColor(baseColor, 0.4), pt: 1.5 },
        rectRadius: 0.05,
        shadow: makeShadow(),
      });

      // Number badge (white circle on colored card)
      slide.addShape(pres.shapes.OVAL, {
        x: left + 0.12, y: y + 0.1, w: 0.26, h: 0.26,
        fill: { color: "FFFFFF" },
        line: { type: "none" },
      });
      slide.addText(String(idx + 1), {
        x: left + 0.12, y: y + 0.1, w: 0.26, h: 0.26,
        fontSize: 9, bold: true, color: colors[idx % colors.length],
        align: "center", valign: "middle",
      });

      // White text on colored shape for contrast
      const textStr = String(item).trim();
      const displayText = textStr.length > 90 ? textStr.substring(0, 87) + "..." : textStr;
      slide.addText(displayText, {
        x: left + 0.1, y: y + 0.42, w: boxW - 0.2, h: boxH - 0.52,
        fontSize: 10, color: palette.text_light,
        align: "center", valign: "middle",
        wrap: true,
      });
    });
  }
}

function addClosingSlide(text) {
  const slide = pres.addSlide(masterName ? { masterName } : undefined);
  applyBg(slide, "title");

  slide.addShape(pres.shapes.RECTANGLE, {
    x: 0, y: SLIDE_H - 1.2, w: SLIDE_W, h: 1.2,
    fill: { color: palette.primary, transparency: 40 },
    line: { type: "none" },
  });

  slide.addText(text || "Thank You", {
    x: 0.8, y: 1.5, w: 8.4, h: 2.5,
    fontSize: 34, bold: true, color: palette.text_light,
    align: "center", valign: "middle",
    shadow: makeShadow(),
  });
}

// ─── Main Rendering Pipeline ─────────────────────────────────────────────────
const deckTitle = synthesis.deck_title || "Presentation";
const clientName = synthesis.client_name || "";
const pptPayload = synthesis.ppt_payload || [];

addTitleSlide(deckTitle, clientName);

for (const slide of pptPayload) {
  if (!slide || typeof slide !== "object") continue;

  const slideType = String(slide.type || "bullet_standard").toLowerCase();
  const header = slide.header || "Slide";
  const bullets = coerceLines(slide.bullets && slide.bullets.length ? slide.bullets : slide.content);

  switch (slideType) {
    case "partition":
    case "section":
    case "section_divider":
    case "section_break":
    case "divider":
      addPartitionSlide(header);
      break;

    case "two_column":
    case "two_columns":
      addTwoColumnSlide(header, slide.columns || []);
      break;

    case "table":
      addTableSlide(header, slide.headers || [], slide.rows || []);
      break;

    case "chart":
      addChartSlide(header, slide.chart_type || "bar", slide.chart_data || {});
      break;

    case "smartart":
      addSmartArtSlide(header, slide.items || [], slide.diagram_type || "process");
      break;

    case "closing":
      addClosingSlide(header);
      break;

    default:
      addBulletSlide(header, bullets.slice(0, 7));
      break;
  }
}

// ─── Write Output ────────────────────────────────────────────────────────────
pres.writeFile({ fileName: outputPath })
  .then(() => {
    console.log(JSON.stringify({ success: true, output: outputPath }));
  })
  .catch((err) => {
    console.error(`Failed to write PPTX: ${err.message}`);
    process.exit(1);
  });
