// Minimal WebGL viewer: build plate, shaded model, and layer toolpaths.
"use strict";

const PATH_COLORS = {
  1: [1.0, 0.36, 0.36],  // outer wall
  2: [1.0, 0.70, 0.28],  // inner wall
  3: [0.31, 0.64, 1.0],  // infill
  4: [0.72, 0.49, 1.0],  // top/bottom skin
  5: [0.30, 0.76, 0.54], // skirt / brim
  6: [0.60, 0.63, 0.68], // support
  7: [0.82, 0.82, 0.82], // other
};
const PATH_NAMES = { 1: "Outer wall", 2: "Inner wall", 3: "Infill", 4: "Top / bottom", 5: "Skirt / brim", 6: "Support", 7: "Other" };

const M4 = {
  perspective(fovy, aspect, near, far) {
    const f = 1 / Math.tan(fovy / 2), nf = 1 / (near - far);
    return new Float32Array([f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) * nf, -1, 0, 0, 2 * far * near * nf, 0]);
  },
  lookAt(e, c, up) {
    let zx = e[0] - c[0], zy = e[1] - c[1], zz = e[2] - c[2];
    let l = Math.hypot(zx, zy, zz); zx /= l; zy /= l; zz /= l;
    let xx = up[1] * zz - up[2] * zy, xy = up[2] * zx - up[0] * zz, xz = up[0] * zy - up[1] * zx;
    l = Math.hypot(xx, xy, xz) || 1; xx /= l; xy /= l; xz /= l;
    const yx = zy * xz - zz * xy, yy = zz * xx - zx * xz, yz = zx * xy - zy * xx;
    return new Float32Array([xx, yx, zx, 0, xy, yy, zy, 0, xz, yz, zz, 0,
      -(xx * e[0] + xy * e[1] + xz * e[2]), -(yx * e[0] + yy * e[1] + yz * e[2]), -(zx * e[0] + zy * e[1] + zz * e[2]), 1]);
  },
  mul(a, b) {
    const o = new Float32Array(16);
    for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) {
      let s = 0;
      for (let k = 0; k < 4; k++) s += a[k * 4 + j] * b[i * 4 + k];
      o[i * 4 + j] = s;
    }
    return o;
  },
};

class Viewer {
  constructor(canvas) {
    this.canvas = canvas;
    const gl = canvas.getContext("webgl", { antialias: true });
    if (!gl) throw new Error("WebGL is not available in this browser");
    this.gl = gl;
    gl.getExtension("OES_element_index_uint");
    this.meshProg = this._program(
      `attribute vec3 p; attribute vec3 n; uniform mat4 mvp; varying vec3 vn;
       void main(){ vn = n; gl_Position = mvp * vec4(p, 1.0); }`,
      `precision mediump float; varying vec3 vn; uniform vec3 color; uniform float lit;
       void main(){ vec3 N = normalize(vn);
         float d1 = abs(dot(N, normalize(vec3(0.4, -0.7, 0.8))));
         float d2 = abs(dot(N, normalize(vec3(-0.6, 0.5, 0.3))));
         float l = mix(1.0, 0.32 + 0.6 * d1 + 0.25 * d2, lit);
         gl_FragColor = vec4(color * l, 1.0); }`);
    this.lineProg = this._program(
      `attribute vec3 p; attribute vec3 c; uniform mat4 mvp; varying vec3 vc;
       void main(){ vc = c; gl_Position = mvp * vec4(p, 1.0); }`,
      `precision mediump float; varying vec3 vc; uniform float dim;
       void main(){ gl_FragColor = vec4(vc * dim, 1.0); }`);
    this.mode = "model";
    this.mesh = null;
    this.paths = null;
    this.layer = 0;
    this.onlyLayer = false;
    this.bed = [225, 145, 150];
    this.cam = { yaw: -Math.PI / 2 - 0.35, pitch: 0.62, dist: 330, target: [0, 0, 20] };
    this._bindInput();
    this.setBed(225, 145, 150);
    new ResizeObserver(() => this.draw()).observe(canvas);
  }

  _program(vs, fs) {
    const gl = this.gl;
    const mk = (type, src) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      return s;
    };
    const p = gl.createProgram();
    gl.attachShader(p, mk(gl.VERTEX_SHADER, vs));
    gl.attachShader(p, mk(gl.FRAGMENT_SHADER, fs));
    gl.linkProgram(p);
    return p;
  }

  _buffer(data) {
    const gl = this.gl, b = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, b);
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    return b;
  }

  setBed(w, d, h) {
    this.bed = [w, d, h];
    const lines = [], cols = [];
    const add = (x0, y0, x1, y1, c) => { lines.push(x0, y0, 0, x1, y1, 0); cols.push(...c, ...c); };
    const g = [0.24, 0.26, 0.31], g2 = [0.33, 0.36, 0.42], edge = [0.55, 0.58, 0.64];
    for (let x = 0; x <= w / 2; x += 10) { add(x, -d / 2, x, d / 2, x % 50 ? g : g2); if (x) add(-x, -d / 2, -x, d / 2, x % 50 ? g : g2); }
    for (let y = 0; y <= d / 2; y += 10) { add(-w / 2, y, w / 2, y, y % 50 ? g : g2); if (y) add(-w / 2, -y, w / 2, -y, y % 50 ? g : g2); }
    add(-w / 2, -d / 2, w / 2, -d / 2, edge); add(w / 2, -d / 2, w / 2, d / 2, edge);
    add(w / 2, d / 2, -w / 2, d / 2, edge); add(-w / 2, d / 2, -w / 2, -d / 2, edge);
    // build volume outline (top)
    const v = [[-w / 2, -d / 2], [w / 2, -d / 2], [w / 2, d / 2], [-w / 2, d / 2]];
    const vc = [0.2, 0.22, 0.27];
    for (let i = 0; i < 4; i++) {
      const [a, b] = [v[i], v[(i + 1) % 4]];
      lines.push(a[0], a[1], h, b[0], b[1], h); cols.push(...vc, ...vc);
      lines.push(a[0], a[1], 0, a[0], a[1], h); cols.push(...vc, ...vc);
    }
    // front marker
    add(-8, -d / 2 - 4, 8, -d / 2 - 4, [1.0, 0.54, 0.24]);
    this.bedLines = { pos: this._buffer(new Float32Array(lines)), col: this._buffer(new Float32Array(cols)), count: lines.length / 3 };
    const z = -0.05;
    const quad = new Float32Array([-w / 2, -d / 2, z, w / 2, -d / 2, z, w / 2, d / 2, z, -w / 2, -d / 2, z, w / 2, d / 2, z, -w / 2, d / 2, z]);
    const qn = new Float32Array(18); for (let i = 0; i < 6; i++) qn[i * 3 + 2] = 1;
    this.bedQuad = { pos: this._buffer(quad), nrm: this._buffer(qn), count: 6 };
    this.cam.dist = Math.max(w, d) * 1.45;
    this.draw();
  }

  setMesh(tris) {
    if (!tris || !tris.length) { this.mesh = null; this.draw(); return; }
    const n = tris.length / 9;
    const nrm = new Float32Array(tris.length);
    let zmax = 0;
    for (let i = 0; i < n; i++) {
      const o = i * 9;
      const ux = tris[o + 3] - tris[o], uy = tris[o + 4] - tris[o + 1], uz = tris[o + 5] - tris[o + 2];
      const vx = tris[o + 6] - tris[o], vy = tris[o + 7] - tris[o + 1], vz = tris[o + 8] - tris[o + 2];
      let nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
      const l = Math.hypot(nx, ny, nz) || 1; nx /= l; ny /= l; nz /= l;
      for (let k = 0; k < 3; k++) { nrm[o + k * 3] = nx; nrm[o + k * 3 + 1] = ny; nrm[o + k * 3 + 2] = nz; zmax = Math.max(zmax, tris[o + k * 3 + 2]); }
    }
    this.mesh = { pos: this._buffer(tris), nrm: this._buffer(nrm), count: n * 3, zmax };
    this.cam.target[2] = Math.min(zmax / 2, 60);
    this.draw();
  }

  setToolpaths(buf) {
    if (!buf || buf.byteLength < 8) { this.paths = null; this.draw(); return 0; }
    const dv = new DataView(buf);
    const n = dv.getUint32(0, true), L = dv.getUint32(4, true);
    if (!n) { this.paths = null; this.draw(); return 0; }
    let off = 8;
    const layerZ = new Float32Array(buf, off, L); off += L * 4;
    const starts = new Uint32Array(buf, off, L); off += L * 4;
    const coords = new Float32Array(buf, off, n * 6); off += n * 24;
    const types = new Uint8Array(buf, off, n);
    const cols = new Float32Array(n * 6);
    const present = new Set();
    for (let i = 0; i < n; i++) {
      const c = PATH_COLORS[types[i]] || PATH_COLORS[7];
      present.add(types[i]);
      cols.set(c, i * 6); cols.set(c, i * 6 + 3);
    }
    const gl = this.gl;
    if (this.paths) { gl.deleteBuffer(this.paths.pos); gl.deleteBuffer(this.paths.col); }
    this.paths = { pos: this._buffer(coords), col: this._buffer(cols), n, layerZ: Array.from(layerZ), starts: Array.from(starts), present };
    this.layer = L - 1;
    this.draw();
    return L;
  }

  setMode(m) { this.mode = m; this.draw(); }
  setLayer(i, only) { this.layer = i; this.onlyLayer = !!only; this.draw(); }

  _bindInput() {
    const c = this.canvas;
    let drag = null;
    c.addEventListener("contextmenu", e => e.preventDefault());
    c.addEventListener("mousedown", e => { drag = { x: e.clientX, y: e.clientY, pan: e.button === 2 || e.shiftKey }; });
    window.addEventListener("mouseup", () => drag = null);
    window.addEventListener("mousemove", e => {
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      drag.x = e.clientX; drag.y = e.clientY;
      if (drag.pan) {
        // move the target opposite to the camera's right vector (-sin yaw, cos yaw)
        const s = this.cam.dist / 700, y = this.cam.yaw;
        this.cam.target[0] += Math.sin(y) * dx * s;
        this.cam.target[1] -= Math.cos(y) * dx * s;
        this.cam.target[2] += dy * s;
      } else {
        this.cam.yaw -= dx * 0.008;
        this.cam.pitch = Math.max(-0.2, Math.min(1.55, this.cam.pitch + dy * 0.008));
      }
      this.draw();
    });
    c.addEventListener("wheel", e => {
      e.preventDefault();
      this.cam.dist = Math.max(20, Math.min(2000, this.cam.dist * Math.exp(e.deltaY * 0.0012)));
      this.draw();
    }, { passive: false });
  }

  draw() {
    if (this._raf) return;
    this._raf = requestAnimationFrame(() => { this._raf = null; this._render(); });
  }

  _attr(prog, name, buf, size) {
    const gl = this.gl, loc = gl.getAttribLocation(prog, name);
    if (loc < 0) return;
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, size, gl.FLOAT, false, 0, 0);
  }

  _render() {
    const gl = this.gl, c = this.canvas, dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round(c.clientWidth * dpr)), h = Math.max(1, Math.round(c.clientHeight * dpr));
    if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
    gl.viewport(0, 0, w, h);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);

    const cam = this.cam, t = cam.target;
    const eye = [t[0] + cam.dist * Math.cos(cam.pitch) * Math.cos(cam.yaw),
                 t[1] + cam.dist * Math.cos(cam.pitch) * Math.sin(cam.yaw),
                 t[2] + cam.dist * Math.sin(cam.pitch)];
    const proj = M4.perspective(0.75, w / h, 1, 5000);
    const mvp = M4.mul(proj, M4.lookAt(eye, t, [0, 0, 1]));

    // bed plate
    gl.useProgram(this.meshProg);
    gl.uniformMatrix4fv(gl.getUniformLocation(this.meshProg, "mvp"), false, mvp);
    gl.uniform3f(gl.getUniformLocation(this.meshProg, "color"), 0.13, 0.145, 0.17);
    gl.uniform1f(gl.getUniformLocation(this.meshProg, "lit"), 0.0);
    this._attr(this.meshProg, "p", this.bedQuad.pos, 3);
    this._attr(this.meshProg, "n", this.bedQuad.nrm, 3);
    gl.drawArrays(gl.TRIANGLES, 0, this.bedQuad.count);

    // model
    if (this.mode === "model" && this.mesh) {
      gl.uniform3f(gl.getUniformLocation(this.meshProg, "color"), 1.0, 0.56, 0.26);
      gl.uniform1f(gl.getUniformLocation(this.meshProg, "lit"), 1.0);
      this._attr(this.meshProg, "p", this.mesh.pos, 3);
      this._attr(this.meshProg, "n", this.mesh.nrm, 3);
      gl.drawArrays(gl.TRIANGLES, 0, this.mesh.count);
    }

    // lines: grid + toolpaths
    gl.useProgram(this.lineProg);
    gl.uniformMatrix4fv(gl.getUniformLocation(this.lineProg, "mvp"), false, mvp);
    const dimLoc = gl.getUniformLocation(this.lineProg, "dim");
    gl.uniform1f(dimLoc, 1.0);
    this._attr(this.lineProg, "p", this.bedLines.pos, 3);
    this._attr(this.lineProg, "c", this.bedLines.col, 3);
    gl.drawArrays(gl.LINES, 0, this.bedLines.count);

    if (this.mode === "paths" && this.paths) {
      const P = this.paths, L = P.starts.length, li = Math.max(0, Math.min(L - 1, this.layer));
      const s0 = P.starts[li], s1 = li + 1 < L ? P.starts[li + 1] : P.n;
      this._attr(this.lineProg, "p", P.pos, 3);
      this._attr(this.lineProg, "c", P.col, 3);
      if (!this.onlyLayer && s0 > 0) {
        gl.uniform1f(dimLoc, 0.5);
        gl.drawArrays(gl.LINES, 0, s0 * 2);
      }
      gl.uniform1f(dimLoc, 1.0);
      gl.drawArrays(gl.LINES, s0 * 2, (s1 - s0) * 2);
    }
  }
}

window.Viewer = Viewer;
window.PATH_COLORS = PATH_COLORS;
window.PATH_NAMES = PATH_NAMES;
