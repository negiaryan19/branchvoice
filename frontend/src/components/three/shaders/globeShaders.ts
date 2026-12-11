export const globeVertex = /* glsl */ `
  uniform float uTime;
  uniform float uAudioLevel;
  uniform float uNoiseAmp;
  varying vec3 vNormal;
  varying vec3 vView;
  varying vec3 vPosition;
  vec3 gradient(vec3 p) {
    return normalize(sin(vec3(dot(p, vec3(127.1,311.7,74.7)), dot(p,vec3(269.5,183.3,246.1)), dot(p,vec3(113.5,271.9,124.6)))) * 43758.5453 - floor(sin(vec3(dot(p, vec3(127.1,311.7,74.7)), dot(p,vec3(269.5,183.3,246.1)), dot(p,vec3(113.5,271.9,124.6)))) * 43758.5453) - .5);
  }
  float simplex(vec3 p) {
    vec3 cell = floor(p + dot(p, vec3(1.0/3.0)));
    vec3 a = p - cell + dot(cell, vec3(1.0/6.0));
    vec3 order = step(a.yzx, a.xyz);
    vec3 i1 = min(order, 1.0-order.zxy);
    vec3 i2 = max(order, 1.0-order.zxy);
    vec3 b = a-i1+1.0/6.0;
    vec3 c = a-i2+1.0/3.0;
    vec3 d = a-.5;
    vec4 w = max(.6-vec4(dot(a,a), dot(b,b), dot(c,c), dot(d,d)), 0.0);
    w *= w;
    return 32.0*dot(w*w,vec4(dot(gradient(cell),a),dot(gradient(cell+i1),b),dot(gradient(cell+i2),c),dot(gradient(cell+1.0),d)));
  }
  void main() {
    float ripple = simplex(position*2.2 + vec3(uTime*.18));
    vec3 displaced = position + normal*ripple*(uNoiseAmp + uAudioLevel*.17);
    vec4 mv = modelViewMatrix * vec4(displaced,1.0);
    vNormal = normalize(normalMatrix * normal);
    vView = -mv.xyz;
    vPosition = position;
    gl_Position = projectionMatrix * mv;
  }
`

export const globeFragment = /* glsl */ `
  uniform float uTime;
  uniform vec3 uColor;
  uniform vec3 uSecondary;
  uniform float uAudioLevel;
  uniform float uScan;
  uniform float uRecovery;
  uniform sampler2D uLand;
  varying vec3 vNormal;
  varying vec3 vView;
  varying vec3 vPosition;
  const float PI = 3.14159265359;
  void main() {
    vec3 p = normalize(vPosition);
    vec2 uv = vec2(atan(p.z,p.x)/(2.0*PI)+.5, asin(clamp(p.y,-1.0,1.0))/PI+.5);
    vec2 grid = abs(fract(uv*vec2(36.0,18.0)-.5)-.5) / max(fwidth(uv*vec2(36.0,18.0)),vec2(.0001));
    float meridian = 1.0-min(min(grid.x,grid.y),1.0);
    float land = texture2D(uLand,uv).r;
    vec2 pointCell = fract(uv*vec2(190.0,95.0))-.5;
    float dots = (1.0-smoothstep(.14,.28,length(pointCell)))*land;
    float fresnel = pow(max(1.0-max(dot(normalize(vNormal),normalize(vView)),0.0),0.0),3.0);
    float scan = exp(-35.0*abs(p.y-sin(uTime*1.8)))*uScan;
    float recovery = .5+.5*sin(p.y*7.0+uTime);
    vec3 tint = mix(uColor,uSecondary,uRecovery*recovery*.8);
    vec3 darkGlass = vec3(.009,.025,.031) + tint*land*.026;
    vec3 light = tint*(meridian*.16 + dots*.52 + fresnel*.85 + scan*.35);
    light += uSecondary*dots*uAudioLevel*.6;
    gl_FragColor = vec4(darkGlass+light,1.0);
  }
`

export const haloVertex = /* glsl */ `
  varying vec3 vNormal;
  varying vec3 vView;
  void main() {
    vec4 mv = modelViewMatrix*vec4(position,1.0);
    vNormal = normalize(normalMatrix*normal);
    vView = -mv.xyz;
    gl_Position = projectionMatrix*mv;
  }
`
export const haloFragment = /* glsl */ `
  uniform vec3 uColor;
  varying vec3 vNormal;
  varying vec3 vView;
  void main() {
    float rim = pow(max(1.0-abs(dot(normalize(vNormal),normalize(vView))),0.0),3.0);
    gl_FragColor = vec4(uColor*rim*.45,rim*.20);
  }
`
