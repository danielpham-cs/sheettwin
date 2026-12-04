/**
 * A cell's value as Excel shows it under the cell's number format code, for the formats business sheets use:
 * General; fixed and optional decimals, thousands separators, scaling by trailing commas; percent; scientific;
 * currency and other literal text ("$", "NT$", quoted text, `\x`, `_x` padding); up to four sections
 * (positive;negative;zero;text) with their colors ([Red]); dates and times (y m d h s, AM/PM, elapsed [h]).
 * Not covered, drawn as General instead: fractions, conditions such as [>=100], and fill to the column's width (`*`).
 */

export type Shown = { text: string; color?: string };

const NAMED: Record<string, string> = {
  black: "#000000", white: "#ffffff", red: "#ff0000", green: "#00ff00", blue: "#0000ff", yellow: "#ffff00",
  magenta: "#ff00ff", cyan: "#00ffff",
};
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const DAY_MS = 86_400_000;
const EPOCH = Date.UTC(1899, 11, 30); // serial 0; Excel's false 29 Feb 1900 shifts serials below 61 by a day

type Tok = { lit: string } | { f: string };

/** The sections of a format code, split at `;` outside quotes. */
function sections(nf: string): string[] {
  const out: string[] = [];
  let cur = "", quoted = false;
  for (let i = 0; i < nf.length; i++) {
    const ch = nf[i];
    if (ch === '"') quoted = !quoted;
    if (ch === "\\" && !quoted && i + 1 < nf.length) { cur += ch + nf[++i]; continue; }
    if (ch === ";" && !quoted) { out.push(cur); cur = ""; continue; }
    cur += ch;
  }
  out.push(cur);
  return out;
}

/** A section as literal text and format characters, with its color. Brackets: a color, a currency ([$NT$-404] shows
 * "NT$"), an elapsed time ([h], kept as a format token); conditions and locales are dropped. */
function tokens(sec: string): { toks: Tok[]; color?: string } {
  const toks: Tok[] = [];
  let color: string | undefined;
  for (let i = 0; i < sec.length; i++) {
    const ch = sec[i];
    if (ch === '"') {
      const end = sec.indexOf('"', i + 1);
      toks.push({ lit: sec.slice(i + 1, end < 0 ? undefined : end) });
      i = end < 0 ? sec.length : end;
    } else if (ch === "\\") {
      toks.push({ lit: sec[++i] ?? "" });
    } else if (ch === "_") {
      i++;
      toks.push({ lit: " " }); // room for the next character: a space is close enough
    } else if (ch === "*") {
      i++; // repeat the next character to fill the cell: not drawn
    } else if (ch === "[") {
      const end = sec.indexOf("]", i);
      const inner = sec.slice(i + 1, end < 0 ? undefined : end);
      i = end < 0 ? sec.length : end;
      if (NAMED[inner.toLowerCase()]) color = NAMED[inner.toLowerCase()];
      else if (inner.startsWith("$")) toks.push({ lit: inner.slice(1).split("-")[0] });
      else if (/^(h+|m+|s+)$/i.test(inner)) toks.push({ f: `[${inner.toLowerCase()}]` });
    } else {
      toks.push({ f: ch });
    }
  }
  return { toks, color };
}

const isDate = (toks: Tok[]) => {
  const f = toks.map((t) => ("f" in t ? t.f : "")).join("").replace(/E[+-]/gi, "");
  return /[ymdhs]|\[[hms]+\]|AM\/PM|A\/P/i.test(f) && !/general/i.test(f);
};

/** Round half away from zero at `d` decimals, as Excel does (not binary: 1.005 -> 1.01). */
function fixed(x: number, d: number): string {
  const r = Number(`${Math.round(Number(`${x}e${d}`))}e-${d}`);
  return Number.isFinite(r) ? r.toFixed(d) : x.toFixed(d);
}

export function general(v: number): string {
  if (!Number.isFinite(v)) return "#NUM!";
  if (v === 0) return "0";
  const a = Math.abs(v);
  if (a >= 1e11 || a < 1e-5) {
    const [m, e] = v.toExponential(5).split("e");
    const exp = e.replace(/^[+-]/, "").padStart(2, "0");
    return `${String(+m)}E${e.startsWith("-") ? "-" : "+"}${exp}`;
  }
  let p = 10, s = String(+v.toPrecision(p));
  while (s.length > 11 && p > 1) s = String(+v.toPrecision(--p)); // what fits a default-width column
  return s;
}

function number(v: number, toks: Tok[], signed: boolean): string {
  const fs = toks.map((t) => ("f" in t ? t.f : "")).join("");
  if (/general/i.test(fs)) {
    const lits = toks.map((t) => ("lit" in t ? t.lit : "")).join("");
    return (signed ? "-" : "") + general(Math.abs(v)) + lits;
  }
  const text = (ts: Tok[]) => ts.map((t) => ("lit" in t ? t.lit : t.f)).join("");
  // the digits: from the first placeholder to the last (an exponent's E+ and digits lie in between)
  const isNum = (t: Tok) => "f" in t && /[0#?.,]/.test(t.f);
  const first = toks.findIndex(isNum);
  if (first < 0) return text(toks); // only text: a dash for zero, say
  let last = first;
  toks.forEach((t, k) => { if (isNum(t)) last = k; });
  const prefix = text(toks.slice(0, first));
  const suffix = text(toks.slice(last + 1));
  let pic = toks.slice(first, last + 1).map((t) => ("f" in t ? t.f : "")).join("");
  let x = Math.abs(v) * 100 ** (fs.split("%").length - 1);
  while (pic.endsWith(",")) { pic = pic.slice(0, -1); x /= 1000; } // 0,, shows millions
  const sci = /[Ee][+-]/.exec(pic);
  let body: string;
  if (sci) {
    const mant = pic.slice(0, sci.index), expPic = pic.slice(sci.index + 2);
    const dec = (mant.split(".")[1] ?? "").replace(/[^0#?]/g, "").length;
    const [m, e] = x.toExponential(dec).split("e");
    const n = Number(e);
    body = `${m}E${n < 0 ? "-" : sci[0][1] === "+" ? "+" : ""}${String(Math.abs(n)).padStart(expPic.replace(/[^0]/g, "").length, "0")}`;
  } else {
    const [ip, dp] = pic.split(".");
    const maxDec = (dp ?? "").replace(/[^0#?]/g, "").length;
    const minDec = (dp ?? "").replace(/[^0]/g, "").length;
    const minInt = ip.replace(/[^0]/g, "").length;
    let [i, f = ""] = fixed(x, maxDec).split(".");
    while (f.length > minDec && f.endsWith("0")) f = f.slice(0, -1);
    if (i === "0" && minInt === 0) i = "";
    i = i.padStart(minInt, "0");
    if (ip.includes(",")) i = i.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    body = dp !== undefined ? `${i}.${f}` : i;
  }
  return (signed ? "-" : "") + prefix + body + suffix;
}

/** The serial number of a value Excel would treat as a date: a number, or a date the IR stores as text. */
function serialOf(v: unknown): number | null {
  if (typeof v === "number") return v;
  if (typeof v !== "string") return null;
  const d = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2})(\.\d+)?)?)?$/.exec(v);
  if (d) {
    const ms = Date.UTC(+d[1], +d[2] - 1, +d[3], +(d[4] ?? 0), +(d[5] ?? 0), +(d[6] ?? 0), Math.round(+(d[7] ?? 0) * 1000));
    const s = (ms - EPOCH) / DAY_MS;
    return s < 61 ? s - 1 : s;
  }
  const t = /^(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(v);
  return t ? (+t[1] * 3600 + +t[2] * 60 + +(t[3] ?? 0)) / 86400 : null;
}

function date(serial: number, toks: Tok[]): string {
  const codes = toks.map((t) => ("f" in t ? t.f : "\0"));
  const joined = codes.join("");
  const ampm = /AM\/PM|A\/P/i.test(joined);
  const fraction = /s\.0/i.test(joined); // ss.000: Excel rounds to the second otherwise
  const unit = fraction ? 1 : 1000;
  const d = new Date(EPOCH + Math.round(((serial < 61 ? serial + 1 : serial) * DAY_MS) / unit) * unit);
  // runs of one letter (yyyy, mm, d, ...), AM/PM, fractions of a second, and literal text
  type Run = { code: string; n: number } | { lit: string };
  const runs: Run[] = [];
  const same = (k: number, ch: string) => k < codes.length && codes[k].toLowerCase() === ch;
  for (let k = 0; k < toks.length; k++) {
    const t = toks[k];
    if ("lit" in t) { runs.push({ lit: t.lit }); continue; }
    const c = t.f, low = c.toLowerCase(), ahead = codes.slice(k, k + 5).join("");
    let n = 1;
    if (c.startsWith("[")) runs.push({ code: low, n });
    else if (/^AM\/PM/i.test(ahead)) { runs.push({ code: "ampm", n }); k += 4; }
    else if (/^A\/P/i.test(ahead)) { runs.push({ code: c === "a" ? "ap" : "AP", n }); k += 2; }
    else if ("ymdhs".includes(low)) {
      while (same(k + n, low)) n++;
      runs.push({ code: low, n });
      k += n - 1;
    } else if (c === "." && fraction && same(k + 1, "0")) {
      n = 0;
      while (same(k + 1 + n, "0")) n++;
      runs.push({ code: "frac", n });
      k += n;
    } else runs.push({ lit: c });
  }
  // m is minutes right after an hour or right before a second (literal text in between does not count)
  const coded = runs.map((r, k) => ("code" in r ? k : -1)).filter((k) => k >= 0);
  const codeAt = (i: number) => { const r = runs[coded[i]]; return r && "code" in r ? r.code : null; };
  const minuteAt = (k: number) => {
    const at = coded.indexOf(k), prev = codeAt(at - 1), next = codeAt(at + 1);
    return prev === "h" || prev === "[h]" || prev === "[hh]" || next === "s";
  };
  const pad = (x: number, n: number) => String(x).padStart(n, "0");
  const hours = d.getUTCHours();
  return runs.map((r, k) => {
    if ("lit" in r) return r.lit;
    switch (r.code) {
      case "y": return r.n <= 2 ? pad(d.getUTCFullYear() % 100, 2) : String(d.getUTCFullYear());
      case "m":
        if (r.n <= 2 && minuteAt(k)) return pad(d.getUTCMinutes(), r.n);
        return r.n === 1 ? String(d.getUTCMonth() + 1) : r.n === 2 ? pad(d.getUTCMonth() + 1, 2)
          : r.n === 3 ? MONTHS[d.getUTCMonth()].slice(0, 3) : r.n === 5 ? MONTHS[d.getUTCMonth()][0] : MONTHS[d.getUTCMonth()];
      case "d": return r.n === 1 ? String(d.getUTCDate()) : r.n === 2 ? pad(d.getUTCDate(), 2)
        : r.n === 3 ? DAYS[d.getUTCDay()].slice(0, 3) : DAYS[d.getUTCDay()];
      case "h": { const h = ampm ? (hours % 12 || 12) : hours; return r.n === 1 ? String(h) : pad(h, 2); }
      case "s": return r.n === 1 ? String(d.getUTCSeconds()) : pad(d.getUTCSeconds(), 2);
      case "frac": return `.${pad(d.getUTCMilliseconds(), 3).slice(0, r.n)}`;
      case "ampm": return hours < 12 ? "AM" : "PM";
      case "ap": return hours < 12 ? "a" : "p";
      case "AP": return hours < 12 ? "A" : "P";
      case "[h]": return String(Math.floor(serial * 24));
      case "[hh]": return pad(Math.floor(serial * 24), 2);
      case "[m]": case "[mm]": return pad(Math.floor(serial * 1440), r.code.length - 2);
      case "[s]": case "[ss]": return pad(Math.floor(serial * 86400), r.code.length - 2);
      default: return "";
    }
  }).join("");
}

/** `v` as Excel shows it under number format `nf`. `vtype` is the IR's type of a constant ("date": stored as text). */
export function formatExcel(v: unknown, nf?: string | null, vtype?: string): Shown {
  if (v === null || v === undefined || v === "") return { text: "" };
  if (typeof v === "boolean") return { text: v ? "TRUE" : "FALSE" };
  const code = (nf ?? "").trim();
  const secs = code && code.toLowerCase() !== "general" ? sections(code) : null;
  if (typeof v === "string") {
    const serial = vtype === "date" || (secs && isDate(tokens(secs[0]).toks)) ? serialOf(v) : null;
    if (serial !== null) {
      if (!secs) return { text: v.replace(/ 00:00:00$/, "") };
      const { toks, color } = tokens(secs[0]);
      return { text: isDate(toks) ? date(serial, toks) : number(serial, toks, serial < 0), color };
    }
    const textSec = secs && (secs.length >= 4 ? secs[3] : secs.length === 1 && secs[0].includes("@") ? secs[0] : null);
    if (!textSec) return { text: v };
    const { toks, color } = tokens(textSec);
    return { text: toks.map((t) => ("lit" in t ? t.lit : t.f === "@" ? v : t.f)).join(""), color };
  }
  if (typeof v !== "number") return { text: String(v) };
  if (!secs) return { text: general(v) };
  let sec = secs[0], signed = v < 0;
  if (v < 0 && secs.length >= 2 && secs[1] !== undefined) { sec = secs[1]; signed = false; }
  else if (v === 0 && secs.length >= 3) sec = secs[2];
  const { toks, color } = tokens(sec);
  if (!toks.length) return { text: "", color };
  if (isDate(toks)) return { text: v < 0 ? "#".repeat(8) : date(v, toks), color };
  return { text: number(v, toks, signed), color };
}
