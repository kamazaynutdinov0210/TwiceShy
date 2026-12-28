/* TwiceShy · BLACK VELVET background.
   Draped velvet folds catch a slow pink-to-violet light: the GPU draws them at low resolution behind every page.
   Everything moves on one 600-second loop, so the picture never jumps, and the loop follows the wall clock, so the
   next page carries on where the last one was. Without WebGL the CSS layers in app.css stay in place; with
   prefers-reduced-motion it draws one still frame. No data is read or sent: this file only paints. */
(function () {
  "use strict";
  var host = document.querySelector(".velvet");
  if (!host) return;

  var canvas = document.createElement("canvas");
  canvas.className = "v-gl";
  var attrs = { alpha: false, antialias: false, depth: false, stencil: false, preserveDrawingBuffer: false,
                powerPreference: "low-power", failIfMajorPerformanceCaveat: true };
  var gl = canvas.getContext("webgl", attrs), lite = false;
  if (!gl) {   // software rendering only (a VM, remote desktop, no GPU driver): a smaller, slower picture
    canvas = document.createElement("canvas");
    canvas.className = "v-gl";
    attrs.failIfMajorPerformanceCaveat = false;
    gl = canvas.getContext("webgl", attrs);
    lite = true;
  }
  if (!gl) return;   // no WebGL at all: the CSS clouds stay

  var hp = gl.getShaderPrecisionFormat(gl.FRAGMENT_SHADER, gl.HIGH_FLOAT);
  var precision = hp && hp.precision > 0 ? "highp" : "mediump";

  var VS = "attribute vec2 a; void main() { gl_Position = vec4(a, 0.0, 1.0); }";
  var FS = [
    "precision " + precision + " float;",
    "uniform vec2 uRes;",
    "uniform float uT;",                      // seconds into the 600 s loop
    "const float LOOP = 600.0;",
    "const float TAU = 6.28318530718;",
    "const mat2 OCT = mat2(1.6, 1.2, -1.2, 1.6);",   // each octave: turn and double
    // gradient noise from a sine-free hash: steady for the coordinates used here
    "vec2 hash22(vec2 p) {",
    "  vec3 p3 = fract(vec3(p.xyx) * vec3(0.1031, 0.1030, 0.0973));",
    "  p3 += dot(p3, p3.yzx + 33.33);",
    "  return fract((p3.xx + p3.yz) * p3.zy) * 2.0 - 1.0;",
    "}",
    "float noise(vec2 p) {",
    "  vec2 i = floor(p), f = fract(p);",
    "  vec2 u = f * f * (3.0 - 2.0 * f);",
    "  return mix(mix(dot(hash22(i), f), dot(hash22(i + vec2(1.0, 0.0)), f - vec2(1.0, 0.0)), u.x),",
    "             mix(dot(hash22(i + vec2(0.0, 1.0)), f - vec2(0.0, 1.0)),",
    "                 dot(hash22(i + vec2(1.0, 1.0)), f - vec2(1.0, 1.0)), u.x), u.y);",
    "}",
    "float drape(vec2 p) { return 0.5 * noise(p) + 0.25 * noise(OCT * p) + 0.125 * noise(OCT * OCT * p); }",
    "float swell(vec2 p) { return 0.5 * noise(p) + 0.25 * noise(OCT * p); }",
    "void main() {",
    "  vec2 uv = gl_FragCoord.xy / uRes;",
    "  uv.y = 1.0 - uv.y;",                    // top left is 0,0, like the page
    "  float aspect = uRes.x / uRes.y;",
    "  float w = TAU * uT / LOOP;",            // one turn per loop: every term below is a whole multiple of it
    // the cloth: long diagonal folds; the drape drifts on closed paths, so the loop has no seam
    "  vec2 p = mat2(0.94, -0.34, 0.34, 0.94) * vec2(uv.x * aspect, uv.y) * vec2(0.9, 1.9);",
    "  vec2 drift = vec2(cos(w), sin(w)) * 4.0;",
    "  vec2 q = vec2(swell(p * 0.6 + drift + vec2(0.0, 1.7)),",
    "                swell(p * 0.6 - drift.yx + vec2(5.2, 1.3) + vec2(cos(2.0 * w), sin(3.0 * w)) * 1.2));",
    "  vec2 o = p + 2.2 * q + vec2(sin(2.0 * w), cos(w)) * 0.6;",
    "  float h = drape(o);",
    // the slope of the cloth, measured one pixel apart: smooth light, no blocks when the picture is stretched
    "  float e = 1.9 / uRes.y;",
    "  vec2 g = vec2(drape(o + vec2(e, 0.0)) - h, drape(o + vec2(0.0, e)) - h) / e;",
    "  vec3 n = normalize(vec3(-g * 0.9, 1.0));",
    // velvet glows where it turns away from the eye, and brightest where the moving light falls on it
    "  vec3 L = normalize(vec3(cos(30.0 * w) * 0.9, sin(20.0 * w) * 0.7 + 0.2, 0.55));",
    "  float diff = max(dot(n, L), 0.0);",
    "  float sheen = pow(clamp(1.0 - n.z, 0.0, 1.0), 0.7);",
    "  float gloss = pow(max(reflect(-L, n).z, 0.0), 12.0);",
    "  float lum = sheen * (0.35 + 1.1 * diff) + 0.5 * gloss;",
    // a broad, soft beam crosses the cloth every 24 s
    "  float s = fract(uT / 24.0) * 2.6 - 0.8;",
    "  float beam = exp(-pow(dot(uv - vec2(0.5), normalize(vec2(1.0, 0.45))) + 0.5 - s, 2.0) * 7.0);",
    "  lum *= 0.6 + 1.2 * beam;",
    // pink and violet trade places slowly across the cloth
    "  float hm = 0.5 + 0.5 * sin(15.0 * w + uv.x * 2.4 - uv.y * 1.3 + h * 3.0);",
    "  vec3 pink = vec3(1.0, 0.31, 0.78);",
    "  vec3 violet = vec3(0.54, 0.32, 0.78);",
    "  vec3 base = vec3(0.031, 0.027, 0.039);",   // #08070A
    "  vec3 col = base + mix(violet, pink, hm) * lum * 0.5;",
    // violet light from two corners, breathing
    "  float c1 = exp(-length(uv * vec2(aspect, 1.0)) * 2.2);",
    "  float c2 = exp(-length((uv - vec2(1.0)) * vec2(aspect, 1.0)) * 2.0);",
    "  col += violet * (c1 * (0.10 + 0.04 * sin(20.0 * w)) + c2 * (0.09 + 0.04 * cos(25.0 * w)));",
    // a glint runs along one fold edge, every second 12 s
    "  float cyc = uT / 12.0;",
    "  float run = fract(cyc) * 1.8 - 0.4;",
    "  float gate = step(0.5, fract(floor(cyc) * 0.5));",
    "  float edge = exp(-abs(h - 0.1) * 60.0);",
    "  col += vec3(1.0, 0.55, 0.88) * edge * exp(-pow((uv.x - run) * 3.2, 2.0)) * gate * 0.25;",
    // the middle, where the data is, stays calmer; the brightest light is capped so text keeps its contrast
    "  float d = length((uv - vec2(0.58, 0.52)) * vec2(aspect * 0.75, 1.0));",
    "  col = base + (col - base) * mix(0.6, 1.0, smoothstep(0.2, 0.9, d));",
    "  gl_FragColor = vec4(min(col, vec3(0.36, 0.14, 0.36)), 1.0);",
    "}"
  ].join("\n");

  function compile(type, src) {
    var s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? s : null;
  }
  var vs = compile(gl.VERTEX_SHADER, VS), fs = compile(gl.FRAGMENT_SHADER, FS);
  if (!vs || !fs) return;
  var prog = gl.createProgram();
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return;
  gl.useProgram(prog);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);   // one triangle covers the screen
  var a = gl.getAttribLocation(prog, "a");
  gl.enableVertexAttribArray(a);
  gl.vertexAttribPointer(a, 2, gl.FLOAT, false, 0, 0);
  var uRes = gl.getUniformLocation(prog, "uRes"), uT = gl.getUniformLocation(prog, "uT");

  var SCALE = lite ? 0.25 : 0.4, MAX_W = lite ? 400 : 760, FRAME_MS = 1000 / (lite ? 20 : 30);
  var LOOP = 600, STILL_T = 137;
  var still = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };
  var raf = 0, last = 0, gaps = 0, count = 0, tired = false;

  function size() {   // a small picture, stretched: the cloth is soft anyway, and the GPU stays cool
    var w = Math.min(MAX_W, Math.max(2, Math.round(window.innerWidth * SCALE)));
    var h = Math.max(2, Math.round(w * window.innerHeight / Math.max(1, window.innerWidth)));
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; gl.viewport(0, 0, w, h); }
  }
  function clock() { return (Date.now() / 1000) % LOOP; }
  function draw(t) {
    gl.uniform2f(uRes, canvas.width, canvas.height);
    gl.uniform1f(uT, t);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
  function frame(ts) {
    raf = requestAnimationFrame(frame);
    if (ts - last < FRAME_MS - 2) return;   // 30 frames a second is plenty for slow light
    if (last && count < 90) {   // if the machine cannot keep up, keep a still picture instead
      gaps += ts - last;
      if (++count === 90 && gaps / count > FRAME_MS * 2.5) { tired = true; stop(); }
    }
    last = ts;
    draw(clock());
  }
  function stop() { if (raf) cancelAnimationFrame(raf); raf = 0; }
  function start() {
    stop();
    size();
    if (still.matches || tired) { draw(still.matches ? STILL_T : clock()); return; }   // one still frame
    draw(clock());
    raf = requestAnimationFrame(frame);
  }

  size();
  draw(still.matches ? STILL_T : clock());
  host.insertBefore(canvas, host.querySelector(".v-grain"));   // above the CSS clouds, under the grain
  canvas.addEventListener("transitionend", function () { host.classList.add("gl-on"); }, { once: true });
  requestAnimationFrame(function () { canvas.classList.add("on"); });
  if (still.matches) host.classList.add("gl-on");   // no fade to wait for

  document.addEventListener("visibilitychange", function () { if (document.hidden) stop(); else start(); });
  window.addEventListener("resize", function () { size(); if (!raf) draw(still.matches ? STILL_T : clock()); });
  if (still.addEventListener) still.addEventListener("change", start);
  else if (still.addListener) still.addListener(start);
  canvas.addEventListener("webglcontextlost", function (e) {   // fall back to the CSS layers
    e.preventDefault();
    stop();
    host.classList.remove("gl-on");
    if (canvas.parentNode) canvas.parentNode.removeChild(canvas);
  });
  start();
})();
