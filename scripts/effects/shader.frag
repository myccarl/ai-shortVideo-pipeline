precision highp float;
// One look per template (fx = its place in the list of render.mjs). p goes 0..1 over the clip.
uniform sampler2D A, B;
uniform float p, T;
uniform int fx;
varying vec2 uv;
#define PI 3.14159265
#define ASPECT 0.75

float hash(vec2 q) { q = fract(q * vec2(123.34, 456.21)); q += dot(q, q + 45.32); return fract(q.x * q.y); }
vec2 hash2(vec2 q) { return vec2(hash(q), hash(q + 17.7)); }
float noise(vec2 q) { vec2 i = floor(q), f = fract(q); f = f * f * (3. - 2. * f);
  return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y); }
float fbm(vec2 q) { float s = 0., a = .5; for (int i = 0; i < 5; i++) { s += a * noise(q); q = q * 2.03 + 11.3; a *= .5; } return s; }
float ease(float x) { x = clamp(x, 0., 1.); return x * x * (3. - 2. * x); }
float outExpo(float x) { return x >= 1. ? 1. : 1. - pow(2., -10. * max(x, 0.)); }
float luma(vec3 c) { return dot(c, vec3(.3, .59, .11)); }
vec2 zoom(vec2 q, float z, vec2 at) { return (q - at) / z + at; }
vec4 cut(sampler2D t, vec2 q) { vec4 c = texture2D(t, clamp(q, .001, .999)); if (q.x < 0. || q.x > 1. || q.y > 1.) c.a = 0.; return c; }
vec3 full(sampler2D t, vec2 q) { return texture2D(t, clamp(q, .002, .998)).rgb; }
vec3 blur(sampler2D t, vec2 q, float r) { vec3 s = vec3(0.); for (int i = 0; i < 24; i++) { float a = float(i) * 2.39996, d = sqrt(float(i) / 24.) * r; s += full(t, q + vec2(cos(a), sin(a) * ASPECT) * d); } return s / 24.; }
vec3 zoomBlur(sampler2D t, vec2 q, vec2 at, float z, float r) { vec3 s = vec3(0.); for (int i = 0; i < 16; i++) s += full(t, zoom(q, z * (1. + r * float(i) / 16.), at)); return s / 16.; }
vec3 sideBlur(sampler2D t, vec2 q, float r) { vec3 s = vec3(0.); for (int i = 0; i < 20; i++) { vec2 k = q + vec2((float(i) / 19. - .5) * r, 0.); k.x = abs(mod(k.x + 1., 2.) - 1.); s += full(t, k); } return s / 20.; }
// soft light from one side, only near the outline of the cut-out (the picture border is no outline)
float rim(sampler2D t, vec2 q, vec2 dir) { float a = cut(t, q).a, s = 0.; for (int i = 1; i <= 6; i++) s += a - texture2D(t, clamp(q + dir * float(i) * .008, .001, .999)).a; return clamp(s / 3.5, 0., 1.) * a; }
// out-of-focus lights
vec3 bokeh(vec2 q, float n, vec3 c1, vec3 c2, float seed) { vec3 s = vec3(0.); vec2 g = vec2(q.x * ASPECT, q.y) * n, id = floor(g);
  for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) { vec2 c = id + vec2(x, y); vec2 h = hash2(c + seed); float r = .18 + .34 * hash(c + seed + 3.); float d = length(g - c - h);
    float k = smoothstep(r, r - .07, d) * (.55 + .45 * smoothstep(r - .14, r, d)); s += k * mix(c1, c2, step(.5, hash(c + seed + 9.))) * pow(hash(c + seed + 5.), 1.6) * (.8 + .2 * sin(T * 2. + h.x * 20.)); } return s; }
// falling or rising specks: x = density, y = speed
float specks(vec2 q, float n, vec2 v, float r, float seed) { vec2 g = vec2(q.x * ASPECT, q.y) * n - v * T; vec2 id = floor(g), h = hash2(id + seed); vec2 d = fract(g) - .2 - .6 * h; d.x += .12 * sin(T * 2. + h.y * 40.); return smoothstep(r, r * .25, length(d)) * step(.45, hash(id + seed + 7.)); }
vec3 over(vec3 back, vec4 f) { return mix(back, f.rgb, f.a); }
vec3 grade(vec3 c, float contrast, float sat) { c = mix(vec3(luma(c)), c, sat); return clamp((c - .5) * contrast + .5, 0., 1.); }

vec3 pushIn() { float z = ease(p); vec2 at = vec2(.52, .62);
  vec2 q = zoom(uv, mix(1.02, 1.75, z), at); vec4 f = cut(A, q); vec3 back = blur(B, zoom(uv, mix(1.1, 1.35, z), at), .05) * .75;
  f.rgb = grade(f.rgb, 1.12, .95) * vec3(1.04, .97, .9); return over(back, f) + rim(A, q, vec2(1., .3)) * vec3(.55, .32, .12); }
vec3 orbit() { float a = sin(p * 2. * PI), c = cos(p * 2. * PI);
  vec3 back = vec3(.03, .05, .11) + bokeh(uv + vec2(-a * .55, 0.), 5., vec3(1., .62, .25), vec3(.3, .55, 1.), 2.) * .9 + bokeh(uv + vec2(-a * .33, .1), 9., vec3(1., .8, .5), vec3(.9, .3, .3), 8.) * .35;
  vec2 q = zoom(uv, 1.12, vec2(.5, .2)); q.x += a * .06 + (q.x - .5) * (q.x - .5) * a * .22; vec4 f = cut(A, q); f.rgb = grade(f.rgb, 1.15, .95) * (.72 + .5 * smoothstep(-.6, .6, (uv.x - .5) * -a * 2. + .25));
  return over(back, f) + rim(A, q, vec2(1., .2)) * vec3(1., .55, .2) * (.12 + .4 * max(a, 0.)) + rim(A, q, vec2(-1., .2)) * vec3(.25, .5, 1.) * (.12 + .4 * max(-a, 0.)); }
vec3 dolly() { float k = ease(p < .5 ? p * 2. : 2. - p * 2.); vec2 at = vec2(.5, .6); vec2 d = uv - at;
  vec3 back = full(B, at + d / mix(2.6, 1.05, k) * (1. + .5 * k * dot(d, d))) * .8; back = mix(back, blur(B, at + d / mix(2.6, 1.05, k), .012) * .8, .5);
  vec2 q = zoom(uv, 1.02 + .03 * k, vec2(.5, .3)); vec4 f = cut(A, q); f.rgb = grade(f.rgb, 1.15, .85) * vec3(1.05, .93, .8) * .95; return over(back, f) * (1. - .5 * dot(d, d)); }
vec3 crash() { float t = fract(p), k = outExpo((t - .3) * 5.) * step(.3, t); float back = ease((t - .9) * 10.); k *= 1. - back; float v = t > .3 && t < .52 ? exp(-(t - .3) * 14.) : 0.;
  vec2 q = uv + vec2(noise(vec2(T * 30., 1.)) - .5, noise(vec2(3., T * 30.)) - .5) * .05 * v; vec3 c = zoomBlur(A, q, vec2(.42, .6), mix(1.02, 1.95, k), v * .5);
  return grade(c * .86, 1.18, .85) * vec3(.94, 1., 1.06); }
vec3 crane() { float k = ease(p < .5 ? p * 2. : 2. - p * 2.); vec2 q = uv; float persp = mix(.35, -.18, k); q.x = .5 + (q.x - .5) * (1. + persp * (q.y - .5)); q = zoom(q, mix(1.9, 1.04, k), vec2(.5, mix(.78, .5, k)));
  vec3 c = grade(full(A, q), 1.12, 1.15); return c + vec3(.9, .5, .2) * .12 * smoothstep(.3, 1., uv.y) * k; }
vec3 whip() { float t = p * 2., s = step(1., t); t = fract(t); float k = smoothstep(.62, .82, t), v = k * (1. - k) * 4.; vec2 q = uv; vec3 a, b; float x = q.x + k * 1.;
  float over_ = sin(clamp((t - .82) / .18, 0., 1.) * PI) * .015; q.x = x + over_; if (s < .5) { a = sideBlur(A, vec2(q.x, q.y), v * .8 + .001); b = sideBlur(B, vec2(q.x - 1., q.y), v * .8 + .001); } else { a = sideBlur(B, vec2(q.x, q.y), v * .8 + .001); b = sideBlur(A, vec2(q.x - 1., q.y), v * .8 + .001); }
  return grade(mix(a, b, smoothstep(1. - .25 * v, 1.0001 + .25 * v, x)), 1.12, 1.05); }

vec3 neon() { float f1 = .75 + .25 * step(.12, noise(vec2(T * 9., 2.))), s = sin(p * 2. * PI);
  vec3 back = vec3(.03, .01, .07) + bokeh(uv + vec2(p * .2, 0.), 6., vec3(1., .1, .6), vec3(.05, .8, 1.), 4.) * 1.1; back += vec3(1., .08, .5) * f1 * smoothstep(.022, .0, abs(length((uv - vec2(.8, .8)) * vec2(ASPECT, 1.)) - .13)) + vec3(1., .1, .55) * f1 * .45 * exp(-9. * abs(length((uv - vec2(.8, .8)) * vec2(ASPECT, 1.)) - .13));
  vec2 q = zoom(uv, 1.06, vec2(.5, 0.)); vec4 f = cut(A, q); float l = luma(f.rgb), x = uv.x + s * .18; vec3 duo = mix(vec3(.05, .75, 1.), vec3(1., .12, .58), smoothstep(.2, .8, x)); f.rgb = pow(l, 1.25) * duo * 1.7 * mix(1., f1, .5) + f.rgb * .16;
  return over(back, f) + rim(A, q, vec2(1., .2)) * vec3(1., .1, .6) * f1 + rim(A, q, vec2(-1., .2)) * vec3(0., .7, 1.); }
vec3 golden() { vec2 sun = vec2(.74 + .04 * sin(p * 2. * PI), .78); float d = length((uv - sun) * vec2(ASPECT, 1.));
  vec3 back = mix(vec3(.78, .32, .1), vec3(1., .72, .35), smoothstep(.0, 1., uv.y)) * .8 + vec3(1., .75, .4) * exp(-d * 4.) + bokeh(uv, 5., vec3(1., .6, .2), vec3(1., .8, .5), 6.) * .25;
  vec2 q = zoom(uv, 1.05 + .03 * sin(p * 2. * PI), vec2(.5, 0.)); vec4 f = cut(A, q); f.rgb = grade(f.rgb, 1.05, .9) * vec3(.95, .68, .48); vec3 c = over(back, f) + rim(A, q, normalize(sun - uv)) * vec3(1.3, .8, .35);
  float a = atan(uv.y - sun.y, uv.x - sun.x); c += vec3(1., .6, .25) * pow(noise(vec2(a * 5. + .8 * sin(p * 2. * PI), 1.)), 2.5) * exp(-d * 2.2) * .4; c += vec3(1., .7, .4) * exp(-d * 5.) * .55; return c + specks(uv, 9., vec2(.15, -.25), .06, 3.) * vec3(1., .8, .5) * .7; }
vec3 rain() { vec2 q = uv, off = vec2(0.); float shine = 0.;
  for (int i = 0; i < 3; i++) { float n = 3.5 + float(i) * 3.; vec2 g = vec2(uv.x * ASPECT, uv.y) * vec2(n, n * .45); float col = floor(g.x), h = hash(vec2(col, float(i) * 9.)); g.y += p * floor(2. + h * 3.) + h * 7.; vec2 id = vec2(col, floor(g.y)), f = fract(g) - .5; f.x += (hash(id) - .5) * .5 + .05 * sin(g.y * 9.);
    float d = length(f * vec2(1., 2.2) - vec2(0., -.3)), drop = smoothstep(.19, .09, d); float trail = smoothstep(.07, .01, abs(f.x)) * smoothstep(-.12, .1, f.y) * smoothstep(.5, .1, f.y); off += (f * drop * 1.1 + vec2(f.x, 0.) * trail * .6); shine += drop * smoothstep(.05, .0, length(f - vec2(-.04, -.08))) + trail * .04; }
  vec2 s = floor(uv * vec2(30., 40.)); vec2 sf = fract(uv * vec2(30., 40.)) - .5 - (hash2(s) - .5) * .5; float sd = smoothstep(.22, .08, length(sf)) * step(.55, hash(s + 2.)); off += sf * sd * .5;
  float clear_ = clamp(length(off) * 12., 0., 1.); vec3 c = mix(blur(A, q, .015) * 1.5, full(A, q - off * .35) * 1.7, clear_); c = grade(c, 1.1, .9) * vec3(.75, .9, 1.15); return c + bokeh(uv + vec2(p * .1, 0.), 5., vec3(1., .55, .2), vec3(.3, .6, 1.), 12.) * .22 + shine * .55; }
vec3 snow() { vec3 back = mix(vec3(.05, .09, .19), vec3(.13, .2, .36), uv.y) + bokeh(uv, 6., vec3(1., .65, .3), vec3(.8, .85, 1.), 21.) * .55; back += specks(uv, 12., vec2(.2, -1.), .1, 5.) * .5;
  vec2 q = zoom(uv, 1.05, vec2(.5, 0.)); vec4 f = cut(A, q); f.rgb = grade(f.rgb, 1.08, .72) * vec3(.78, .9, 1.12); vec3 c = over(back, f) + rim(A, q, vec2(-1., .5)) * vec3(.5, .65, 1.) * .6;
  c += specks(uv, 8., vec2(.3, -1.25), .1, 2.) * .8 + specks(uv, 5., vec2(-.3, -1.25), .13, 8.) * .75 + specks(uv, 2.6, vec2(.25, -1.), .16, 14.) * .4; return c; }
vec3 embers() { float fl = .7 + .3 * noise(vec2(T * 7., 0.)); vec3 back = vec3(.09, .02, .01) + vec3(.8, .2, .03) * fl * pow(fbm(uv * vec2(3., 2.) + vec2(0., -T * .5)), 2.) * (1.25 - uv.y) * 1.5;
  vec2 q = zoom(uv, 1.05, vec2(.5, 0.)); vec4 f = cut(A, q); f.rgb = grade(f.rgb, 1.35, .7) * mix(vec3(1.15, .5, .22), vec3(.3, .2, .25), smoothstep(.1, .95, uv.x)) * fl; vec3 c = over(back, f) + rim(A, q, vec2(-1., -.1)) * vec3(1.4, .5, .1) * fl + rim(A, q, vec2(1., -.1)) * vec3(1., .3, .05) * fl * .7;
  float s = specks(uv, 14., vec2(.6, 2.6), .05, 3.) + specks(uv, 9., vec2(-.5, 2.2), .055, 9.) + specks(uv, 5., vec2(.4, 1.6), .06, 4.); return c + s * vec3(1.8, .75, .2); }
vec3 fog() { vec2 q = zoom(uv, 1.12, vec2(.5 + .05 * sin(p * 2. * PI), .5)); vec3 c = grade(full(A, q), .95, .6) * vec3(.88, .97, 1.08); float a = p * 2. * PI; float f = fbm(uv * vec2(2., 3.2) + vec2(cos(a), sin(a)) * .55 + fbm(uv * 3. + vec2(sin(a), cos(a)) * .3)); float g = fbm(uv * vec2(1.4, 4.) - vec2(cos(a), sin(a)) * .8 + 7.);
  float m = smoothstep(.32, .78, f) * .85 + smoothstep(.4, .8, g) * .5 * (1. - uv.y); return mix(c, vec3(.86, .9, .95) + .1 * vec3(1., .8, .5) * smoothstep(.4, 1., uv.y), clamp(m, 0., .92)); }
vec3 film() { float fr = floor(T * 12.); vec2 q = uv + (hash2(vec2(fr, 1.)) - .5) * .008; q = zoom(q, 1.06 + .03 * sin(p * 2. * PI), vec2(.5, .5)); float l = luma(blur(A, q, .003)); l = pow(l, 1.2) * 1.25; l = (l - .5) * 1.2 + .5; l *= .92 + .14 * hash(vec2(fr, 4.)); l += (hash(uv * 400. + fr) - .5) * .2;
  float x = hash(vec2(fr, 7.)); l += smoothstep(.0022, 0., abs(uv.x - x)) * .5 * step(.35, hash(vec2(fr, 8.))); l += smoothstep(.0016, 0., abs(uv.x - fract(x * 3.1) - .003 * sin(uv.y * 9.))) * .4 * step(.6, hash(vec2(fr, 9.))); vec2 b = hash2(vec2(fr, 11.)); l -= smoothstep(.018, .012, length((uv - b) * vec2(ASPECT, 1.) + .006 * noise(uv * 60.))) * step(.6, hash(vec2(fr, 12.)));
  vec2 d = uv - .5; l *= 1. - 1.1 * dot(d, d); return l * vec3(1.04, 1., .9); }

vec3 gone(float side, vec2 q) { return side < .5 ? full(A, q) : full(B, q); }
float half_() { return p < .5 ? 0. : 1.; }
float phase() { return fract(p * 2.); }
vec3 burn() { float t = clamp((phase() - .28) / .62, 0., 1.), s = half_(); float d = length((uv - vec2(.45, .5)) * vec2(ASPECT, 1.)); float n = fbm(uv * vec2(4.5, 6.)) * .55 + fbm(uv * 17.) * .14; float e = d + n * .75 - t * 1.65 + .12; if (t <= 0.) return gone(s, uv);
  vec3 a = gone(s, uv), b = gone(1. - s, uv); float char_ = smoothstep(.2, .02, e); a = mix(a, a * vec3(.25, .1, .05), char_); vec3 c = e > 0. ? a : b; float g = exp(-abs(e) * 46.); c += vec3(2.2, .75, .12) * g + vec3(.8, .16, 0.) * exp(-abs(e) * 13.) * .7; c += specks(uv, 12., vec2(.7, 3.), .06, 3.) * vec3(1.8, .7, .15) * smoothstep(0., .2, t) * smoothstep(1., .7, t); return c; }
vec3 ink() { float t = clamp((phase() - .25) / .65, 0., 1.), s = half_(); vec2 w = uv + (vec2(fbm(uv * 4. + t * .5), fbm(uv * 4. + 9. - t * .5)) - .5) * .45; float d = min(length((w - vec2(.32, .68)) * vec2(ASPECT, 1.)), min(length((w - vec2(.72, .4)) * vec2(ASPECT, 1.)) + .08, length((w - vec2(.4, .16)) * vec2(ASPECT, 1.)) + .16));
  float r = t * 1.15, edge = d - r + (fbm(uv * 12.) - .5) * .14; if (t <= 0.) return gone(s, uv); float inside = smoothstep(.02, -.03, edge), core = smoothstep(-.06, -.32, edge + (fbm(uv * 7.) - .5) * .15); vec3 a = gone(s, uv), b = gone(1. - s, uv); vec3 inkc = vec3(.02, .025, .05) + .06 * fbm(uv * 9. + t); return mix(mix(a, inkc, inside), b, max(core, step(.999, t))); }
vec3 glitch() { float t = phase(), s = half_(); float k = smoothstep(.45, .62, t) * smoothstep(1., .84, t) + .25 * step(.93, noise(vec2(floor(t * 24.), 3.))); float fr = floor(T * 14.); float sw = step(.74, t); float row = floor(uv.y * 18.), h = hash(vec2(row, fr)); vec2 q = uv; q.x += (h - .5) * .5 * k * step(.45, h); vec2 bl = floor(uv * vec2(5., 11.)); if (hash(bl + fr) < k * .28) { q += (hash2(bl + fr + 2.) - .5) * .35; sw = 1. - sw; } float d = .035 * k;
  float side = abs(s - sw); vec3 c = vec3(gone(side, fract(q + vec2(d, 0.))).r, gone(side, fract(q)).g, gone(side, fract(q - vec2(d, 0.))).b); c = grade(c, 1.15, 1.1); c *= 1. - .22 * k * step(.5, fract(uv.y * 160.)); if (hash(vec2(row, fr + 5.)) < k * .02) c = mix(c, vec3(.1, 1., .9), .6); return c; }
vec3 shatter() { float t = clamp((phase() - .3) / .65, 0., 1.), s = half_(); vec3 b = gone(1. - s, zoom(uv, 1. + .06 * (1. - ease(t)), vec2(.5))); if (t <= 0.) return gone(s, uv); vec3 c = b * mix(.45, 1., ease(t)); float n = 5.;
  for (int y = -5; y <= 2; y++) for (int x = -2; x <= 2; x++) { vec2 g = vec2(uv.x * ASPECT, uv.y) * n; vec2 id = floor(g) + vec2(x, -y); vec2 ctr = id + .15 + .7 * hash2(id); vec2 home = ctr / n; float del = .28 * length(home - vec2(.38, .5)) + .1 * hash(id + 4.); float k = max(0., t - del); vec2 off = vec2((home.x - .375) * 1.1 * k, .35 * k * hash(id + 8.) - 3.4 * k * k); float a = (hash(id + 1.) - .5) * 9. * k; vec2 r = vec2(uv.x * ASPECT, uv.y) - home - off; r = mat2(cos(a), -sin(a), sin(a), cos(a)) * r; r.x /= max(.12, abs(cos((hash(id + 6.) - .3) * 7. * k))); vec2 src = home + r;
    vec2 gs = src * n, is = floor(gs); float d1 = 9., d2 = 9.; vec2 w = vec2(0.); for (int j = -1; j <= 1; j++) for (int i = -1; i <= 1; i++) { vec2 o = is + vec2(i, j); float d = length(gs - o - .15 - .7 * hash2(o)); if (d < d1) { d2 = d1; d1 = d; w = o; } else if (d < d2) d2 = d; }
    vec2 su = vec2(src.x / ASPECT, src.y); if (length(w - id) < .1 && su.x > 0. && su.x < 1. && su.y > 0. && su.y < 1.) { float e = smoothstep(.07, .0, d2 - d1); c = gone(s, su) * (1. + .5 * sin(a * 1.7) * step(.001, k)) + e * vec3(.75, .85, 1.) * .8; } }
  return c; }
vec3 leak() { float t = phase(), s = half_(); float k = smoothstep(.34, .68, t) * smoothstep(1., .74, t); float x = uv.x + .3 * (fbm(uv * 2. + T * .4) - .5); float band = smoothstep(0., .8, k * 1.9 - abs(x - mix(1.15, .1, smoothstep(.34, .95, t))) * .95); vec3 c = gone(abs(s - step(.69, t)), zoom(uv, 1.03, vec2(.5))); c = grade(c, 1.02, .95); vec3 l = mix(vec3(1., .28, .05), vec3(1., .86, .6), band); return 1. - (1. - c) * (1. - l * band) * (1. - l * band * .7); }

vec3 sweep() { vec2 q = zoom(uv, 1.12, vec2(.35, .3)); vec3 c = full(A, q); float l = luma(c); float gx = luma(full(A, q + vec2(.004, 0.))) - luma(full(A, q - vec2(.004, 0.))), gy = luma(full(A, q + vec2(0., .004))) - luma(full(A, q - vec2(0., .004))); float x = uv.x + uv.y * .35; float b = mix(-.35, 1.75, fract(p * 1.)); float s = exp(-pow((x - b) * 5.5, 2.)), core = exp(-pow((x - b) * 20., 2.)); vec3 g = vec3(1., .82, .55);
  return c * .85 + c * g * s * 3.6 + g * clamp(abs(gx) + abs(gy), 0., 1.) * s * 3.2 + g * core * .05 + g * s * .035; }
vec3 spot() { float t = p, on = smoothstep(.12, .3, t) * smoothstep(1., .93, t); on *= t < .24 ? step(.35, noise(vec2(t * 160., 1.))) : 1.; vec2 q = zoom(uv, 1.02 + .1 * t, vec2(.52, .4)); vec3 c = grade(full(A, q), 1.15, .9); vec2 d = uv - vec2(.55, 1.12); float a = abs(atan(d.x + .02 * sin(t * 3.), -d.y)); float cone = smoothstep(.36, .2, a); float pool = smoothstep(.62, .15, length((uv - vec2(.53, .38)) * vec2(.85, 1.05)));
  vec3 lit = c * vec3(1.15, 1., .8) * pool * 1.5 + vec3(1., .85, .6) * cone * (.13 + .1 * fbm(uv * 4. + vec2(0., T * .15))) * (.3 + uv.y); lit += specks(uv, 16., vec2(.2, -.3), .05, 2.) * cone * .55 * vec3(1., .9, .7); return c * .035 + lit * on; }
vec3 splash() { vec2 at = vec2(.52, .5), d = (uv - at) * vec2(ASPECT, 1.); float r = length(d); float w = 0.; for (int i = 0; i < 3; i++) { float k = fract(p * 2. + float(i) / 3.); w += sin((r - k * .75) * 60.) * exp(-pow((r - k * .75) * 12., 2.)) * (1. - k); } vec2 q = zoom(uv, 1.1, at) + normalize(d + .0001) * w * .014; vec3 c = grade(full(A, q), 1.12, 1.05); c += w * .1;
  for (int i = 0; i < 46; i++) { float f = float(i), h = hash(vec2(f, 1.)), k = fract(p * 2. + hash(vec2(f, 5.)) * .22); float a = PI * (.08 + .84 * h); float v = .6 + .75 * hash(vec2(f, 2.)); vec2 o = vec2(cos(a) * v * .62, sin(a) * v) * k * 1.15 - vec2(0., 1.3 * k * k); float rad = (.006 + .022 * pow(hash(vec2(f, 3.)), 3.)) * (1. - .5 * k); vec2 e = (d - o - vec2(0., -.03)); vec2 vel = normalize(vec2(cos(a) * v * .62, sin(a) * v - 2.6 * k)); e = vec2(dot(e, vec2(-vel.y, vel.x)), dot(e, vel) * .6); float m = smoothstep(rad, rad * .8, length(e)) * smoothstep(0., .05, k) * smoothstep(1., .8, k); vec2 nn = e / rad; if (m > 0.) { vec3 inside = full(A, uv - nn * .07) * 1.15 + .1; inside += smoothstep(.45, .1, length(nn - vec2(-.35, .4))) * .95 + smoothstep(.65, 1., length(nn)) * .22; c = mix(c, inside, m); } } return c; }
vec3 petals() { vec2 q = zoom(vec2(uv.x, uv.y), 1.1, vec2(.4, .3)); vec3 c = full(A, q); c = pow(c, vec3(.8)); c = mix(vec3(luma(c)), c, .45) * vec3(1.15, .82, .9) + vec3(.2, .07, .11) * (.35 + uv.y); c += vec3(1., .75, .8) * .28 * exp(-3.5 * length(uv - vec2(.85, 1.)));
  for (int l = 0; l < 3; l++) { float fl = float(l), n = 4.6 - fl * 1.4; vec2 g = vec2(uv.x * ASPECT, uv.y) * n; g.y += p * (3. + fl) ; g.x += .25 * sin(p * 2. * PI + g.y * .8); vec2 id = floor(g); id.y = mod(id.y, 3. + fl); vec2 h = hash2(id + fl * 13.); if (hash(id + fl * 5.) < .42) continue; vec2 f = fract(g) - .5 - (h - .5) * .35; float a = h.x * 6.28 + sin(p * 2. * PI + h.y * 9.) * 1.2; f = mat2(cos(a), -sin(a), sin(a), cos(a)) * f; f.x /= .35 + .65 * abs(cos(p * 4. * PI + h.x * 9.)); float s = .13 + .05 * h.y; float body = length(f * vec2(1.25 + 1.1 * (f.y / s) * .4, 1.)) - s; float soft = .012 + fl * .035; float m = smoothstep(soft, -soft, body); vec3 pc = mix(vec3(1., .62, .72), vec3(1., .88, .9), smoothstep(-s, s, f.y)) * (.75 + .3 * h.x); c = mix(c, pc, m * (.95 - fl * .16)); } return c; }
vec3 mist() { vec2 q = zoom(uv, 1.08, vec2(.4, .3)); vec3 c = grade(full(A, q), 1.05, .8) * vec3(.9, 1.05, 1.25) * 1.25; float a = p * 2. * PI; vec2 w = uv * vec2(2.2, 3.6) + vec2(cos(a), sin(a)) * .5; float f = fbm(w + fbm(w * 1.4 + vec2(sin(a), -cos(a)) * .4) * 1.5); float h = smoothstep(.62, .02, uv.y + (f - .5) * .45); float m = h * smoothstep(.25, .7, f + .2 * h); c += vec3(.2, .4, .75) * .28 * exp(-4. * length((uv - vec2(.8, .85)))); return mix(c, vec3(.72, .84, 1.) * (.45 + .75 * f), clamp(m, 0., .95)); }
vec3 macro() { float a = p * 2. * PI; vec2 at = vec2(.5 + .17 * sin(a), .5 + .1 * sin(a * 2.)); vec2 q = at + (uv - .5) / 2.3; float focus = .5 + .28 * sin(a + 1.); float r = abs(uv.y - focus); vec3 c = blur(A, q, .001 + .024 * smoothstep(.12, .5, r)); return grade(c, 1.2, 1.12); }

void main() { vec3 c = vec3(0.);
  if (fx == 0) c = pushIn(); else if (fx == 1) c = orbit(); else if (fx == 2) c = dolly(); else if (fx == 3) c = crash(); else if (fx == 4) c = crane(); else if (fx == 5) c = whip();
  else if (fx == 6) c = neon(); else if (fx == 7) c = golden(); else if (fx == 8) c = rain(); else if (fx == 9) c = snow(); else if (fx == 10) c = embers(); else if (fx == 11) c = fog(); else if (fx == 12) c = film();
  else if (fx == 13) c = burn(); else if (fx == 14) c = ink(); else if (fx == 15) c = glitch(); else if (fx == 16) c = shatter(); else if (fx == 17) c = leak();
  else if (fx == 18) c = sweep(); else if (fx == 19) c = spot(); else if (fx == 20) c = splash(); else if (fx == 21) c = petals(); else if (fx == 22) c = mist(); else c = macro();
  gl_FragColor = vec4(clamp(c, 0., 1.), 1.); }
