"""OpenGL renderer (moderngl) for real-world scenes: orthophoto terrain and LoD2 buildings.

Uses a headless OpenGL 3.3 context: on desktops the graphics card, in
containers/servers Mesa's software renderer (llvmpipe). The camera model is
identical to the metadata (same pinhole model, same rotation), so what the KLV
announces is what the picture shows.
"""

from __future__ import annotations

import math

import numpy as np

from .geoscene import VERTEX_FLOATS, GeoScene
from .overlay import Overlay
from .sim import FrameState

_VERTEX_SHADER = """
#version 330
uniform mat4 u_mvp;
in vec3 in_pos;
in vec3 in_normal;
in vec2 in_tex;
in vec2 in_wall;
in vec3 in_color;
in float in_kind;
out vec3 v_pos;
out vec3 v_normal;
out vec2 v_tex;
out vec2 v_wall;
out vec3 v_color;
flat out int v_kind;
void main() {
    gl_Position = u_mvp * vec4(in_pos, 1.0);
    v_pos = in_pos;
    v_normal = in_normal;
    v_tex = in_tex;
    v_wall = in_wall;
    v_color = in_color;
    v_kind = int(in_kind + 0.5);
}
"""

_FRAGMENT_SHADER = """
#version 330
uniform sampler2D u_fine;
uniform sampler2D u_coarse;
uniform vec4 u_fine_box;
uniform vec4 u_coarse_box;
uniform vec3 u_cam;
uniform vec3 u_sun;
uniform vec3 u_haze;
uniform float u_visibility;
in vec3 v_pos;
in vec3 v_normal;
in vec2 v_tex;
in vec2 v_wall;
in vec3 v_color;
flat in int v_kind;
out vec4 f_color;

vec2 box_uv(vec4 box, vec2 t) {
    return vec2((t.x - box.x) / (box.z - box.x), (box.w - t.y) / (box.w - box.y));
}

vec3 grade(vec3 c) {
    // aerial images are slightly hazy: a little more contrast and saturation
    c = clamp((c - 0.5) * 1.12 + 0.48, 0.0, 1.0);
    float l = dot(c, vec3(0.299, 0.587, 0.114));
    return mix(vec3(l), c, 1.08);
}

vec3 ortho(vec2 t) {
    vec2 uf = box_uv(u_fine_box, t);
    vec3 coarse = texture(u_coarse, box_uv(u_coarse_box, t)).rgb;
    vec2 edge = min(uf, 1.0 - uf);
    float w = smoothstep(0.0, 0.03, min(edge.x, edge.y));
    if (w <= 0.0) return grade(coarse);
    return grade(mix(coarse, texture(u_fine, uf).rgb, w));
}

float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }

vec3 arched_windows(vec3 c, vec2 uv) {
    // Romanesque round-arched windows in two rows (brick churches, cloisters)
    float fx = mod(uv.x, 4.4) - 2.2;
    for (int row = 0; row < 2; row++) {
        float y0 = row == 0 ? 3.2 : 9.4;
        float y1 = y0 + 3.0;
        float r = 0.62;
        bool inside = abs(fx) < r && uv.y > y0 && uv.y < y1 - r;
        vec2 d = vec2(fx, uv.y - (y1 - r));
        inside = inside || (uv.y >= y1 - r && length(d) < r);
        if (inside) {
            vec3 glass = vec3(0.10, 0.11, 0.13) + 0.06 * hash(floor(uv / vec2(4.4, 6.0)));
            return mix(c, glass, 0.85);
        }
        // reveal: thin darker margin around the opening
        if (abs(fx) < r + 0.12 && uv.y > y0 - 0.12 && (uv.y < y1 - r || length(d) < r + 0.12)) c *= 0.8;
    }
    return c;
}

vec3 wall_color(vec3 base, vec2 uv, bool windows) {
    // brick / plaster texture variation
    float row = floor(uv.y / 0.075);
    float brick = hash(vec2(floor((uv.x + mod(row, 2.0) * 0.12) / 0.25), row));
    vec3 c = base * (0.92 + 0.12 * brick);
    c *= 0.82 + 0.18 * smoothstep(0.0, 2.5, uv.y);  // darker near the ground
    if (windows && uv.y > 0.7) {
        float fy = mod(uv.y, 3.1);
        float fx = mod(uv.x, 3.6);
        if (fy > 1.0 && fy < 2.35 && fx > 1.25 && fx < 2.35) {
            float frame = (fy < 1.07 || fy > 2.28 || fx < 1.32 || fx > 2.28) ? 1.0 : 0.0;
            vec3 glass = vec3(0.30, 0.34, 0.38) + 0.10 * hash(floor(uv / vec2(3.6, 3.1)));
            c = mix(mix(c, glass, 0.75), vec3(0.88), frame * 0.6);
        }
    }
    return c;
}

void main() {
    vec3 color;
    float lam;
    if (v_kind == 0) {            // terrain: orthophoto, slight slope shading
        lam = max(dot(normalize(v_normal), u_sun), 0.0);
        color = ortho(v_tex) * (0.92 + 0.12 * lam);
    } else if (v_kind == 1) {     // roof: orthophoto with gentle light cue
        lam = max(dot(normalize(v_normal), u_sun), 0.0);
        color = ortho(v_tex) * (0.64 + 0.24 * lam) * vec3(1.0, 0.91, 0.86);  // clay red rather than pink
    } else if (v_kind == 4) {     // distant ground outside the data extent
        color = v_color;
    } else {                      // walls
        vec3 n = normalize(gl_FrontFacing ? v_normal : -v_normal);
        lam = max(dot(n, u_sun), 0.0);
        float sky = 0.5 + 0.5 * (-n.z);
        vec3 wc = wall_color(v_color, v_wall, v_kind == 3);
        if (v_kind == 5) wc = arched_windows(wc, v_wall);
        color = wc * (0.40 + 0.10 * sky + 0.55 * lam);
    }
    float dist = length(v_pos - u_cam);
    float f = 1.0 - exp(-dist / u_visibility);
    f_color = vec4(mix(color, u_haze, f), 1.0);
}
"""

_SKY_VERTEX = """
#version 330
in vec2 in_xy;
out vec2 v_xy;
void main() { v_xy = in_xy; gl_Position = vec4(in_xy, 0.0, 1.0); }
"""

_SKY_FRAGMENT = """
#version 330
uniform mat3 u_rcam;
uniform vec2 u_tan;
uniform vec3 u_haze;
uniform vec3 u_zenith;
in vec2 v_xy;
out vec4 f_color;
void main() {
    vec3 ray = u_rcam * vec3(1.0, v_xy.x * u_tan.x, -v_xy.y * u_tan.y);
    float el = -normalize(ray).z;
    float t = pow(clamp(el / 0.45, 0.0, 1.0), 0.7);
    f_color = vec4(mix(u_haze, u_zenith, t), 1.0);
}
"""


def create_context():
    import moderngl

    errors = []
    for backend in ("egl", None):
        try:
            if backend:
                return moderngl.create_standalone_context(backend=backend)
            return moderngl.create_standalone_context()
        except Exception as exc:  # noqa: BLE001 - try the next backend
            errors.append(f"{backend or 'default'}: {exc}")
    raise RuntimeError("Kein OpenGL-Kontext verfügbar (" + "; ".join(errors) + ")")


def camera_matrices(r_cam_to_ned: np.ndarray, position_ned: np.ndarray, hfov_deg: float, width: int, height: int,
                    near: float = 1.0, far: float = 30_000.0) -> tuple[np.ndarray, np.ndarray]:
    """OpenGL view and projection matrices for the simulator's camera model."""
    m = np.array([[0.0, 1.0, 0.0], [0.0, 0.0, -1.0], [-1.0, 0.0, 0.0]])  # (fwd, right, down) -> GL eye
    rot = m @ r_cam_to_ned.T
    view = np.eye(4)
    view[:3, :3] = rot
    view[:3, 3] = -rot @ np.asarray(position_ned, dtype=float)
    tan_h = math.tan(math.radians(hfov_deg) / 2.0)
    tan_v = tan_h * height / width
    proj = np.zeros((4, 4))
    proj[0, 0] = 1.0 / tan_h
    proj[1, 1] = 1.0 / tan_v
    proj[2, 2] = (far + near) / (near - far)
    proj[2, 3] = 2.0 * far * near / (near - far)
    proj[3, 2] = -1.0
    return view, proj


class GeoRenderer:
    HAZE = (0.78, 0.82, 0.86)
    ZENITH = (0.38, 0.55, 0.78)

    def __init__(self, width: int, height: int, scene: GeoScene, overlay: Overlay | None = None, *,
                 samples: int = 4, visibility_m: float = 5000.0, sun_azimuth_deg: float = 200.0,
                 sun_elevation_deg: float = 45.0) -> None:
        import moderngl

        self.width = int(width)
        self.height = int(height)
        self.scene = scene
        self.overlay = overlay
        self.visibility = float(visibility_m)
        a, e = math.radians(sun_azimuth_deg), math.radians(sun_elevation_deg)
        self.sun = np.array([math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), -math.sin(e)])

        ctx = self.ctx = create_context()
        self.renderer_name = ctx.info.get("GL_RENDERER", "?")
        self.prog = ctx.program(vertex_shader=_VERTEX_SHADER, fragment_shader=_FRAGMENT_SHADER)
        self.sky_prog = ctx.program(vertex_shader=_SKY_VERTEX, fragment_shader=_SKY_FRAGMENT)
        layout = "3f 3f 2f 2f 3f 1f"
        attrs = ("in_pos", "in_normal", "in_tex", "in_wall", "in_color", "in_kind")

        def vao(vertices, indices=None):
            vbo = ctx.buffer(np.ascontiguousarray(vertices, dtype="f4").tobytes())
            ibo = ctx.buffer(np.ascontiguousarray(indices, dtype="u4").tobytes()) if indices is not None else None
            return ctx.vertex_array(self.prog, [(vbo, layout, *attrs)], index_buffer=ibo)

        assert scene.terrain_vertices.shape[1] == VERTEX_FLOATS
        self.vaos = [vao(scene.terrain_vertices, scene.terrain_indices), vao(scene.ring_vertices)]
        if len(scene.building_vertices):
            self.vaos.append(vao(scene.building_vertices))
        quad = np.array([-1, -1, 3, -1, -1, 3], dtype="f4")
        self.sky_vao = ctx.vertex_array(self.sky_prog, [(ctx.buffer(quad.tobytes()), "2f", "in_xy")])

        def texture(img: np.ndarray):
            tex = ctx.texture((img.shape[1], img.shape[0]), 3, np.ascontiguousarray(img).tobytes(), alignment=1)
            tex.build_mipmaps()
            tex.filter = (moderngl.LINEAR_MIPMAP_LINEAR, moderngl.LINEAR)
            tex.repeat_x = tex.repeat_y = False
            try:
                tex.anisotropy = 8.0
            except Exception:  # noqa: BLE001 - not supported everywhere
                pass
            return tex

        self.tex_fine = texture(scene.ortho_fine.image)
        self.tex_coarse = texture(scene.ortho_coarse.image)
        self.prog["u_fine"].value = 0
        self.prog["u_coarse"].value = 1
        self.prog["u_fine_box"].value = tuple(scene.ortho_fine.box)
        self.prog["u_coarse_box"].value = tuple(scene.ortho_coarse.box)
        self.prog["u_sun"].value = tuple(self.sun)
        self.prog["u_haze"].value = self.HAZE
        self.prog["u_visibility"].value = self.visibility
        self.sky_prog["u_haze"].value = self.HAZE
        self.sky_prog["u_zenith"].value = self.ZENITH

        size = (self.width, self.height)
        self.samples = 0
        for s in ([samples] if samples else []) + [0]:
            try:
                color = ctx.renderbuffer(size, 4, samples=s)
                depth = ctx.depth_renderbuffer(size, samples=s)
                self.fbo = ctx.framebuffer([color], depth)
                self.samples = s
                break
            except Exception:  # noqa: BLE001 - MSAA not available: fall back
                continue
        self.resolve = ctx.framebuffer([ctx.renderbuffer(size, 4)]) if self.samples else self.fbo

    def close(self) -> None:
        try:
            self.ctx.release()
        except Exception:  # noqa: BLE001
            pass

    def render_scene(self, state: FrameState) -> np.ndarray:
        import moderngl

        ctx = self.ctx
        cam = state.camera
        view, proj = camera_matrices(state.r_cam_to_ned, state.position_ned, cam.hfov_deg, self.width, self.height)
        mvp = (proj @ view).astype("f4")
        self.fbo.use()
        ctx.viewport = (0, 0, self.width, self.height)
        self.fbo.clear(depth=1.0)
        # sky first; with the depth test disabled it writes no depth
        ctx.disable(moderngl.DEPTH_TEST | moderngl.CULL_FACE)
        self.sky_prog["u_rcam"].write(np.asarray(state.r_cam_to_ned, dtype="f4").T.tobytes())
        self.sky_prog["u_tan"].value = (cam.tan_half_h, cam.tan_half_v)
        self.sky_vao.render(moderngl.TRIANGLES)
        ctx.enable(moderngl.DEPTH_TEST)
        self.prog["u_mvp"].write(mvp.T.tobytes())
        self.prog["u_cam"].value = tuple(float(v) for v in state.position_ned)
        self.tex_fine.use(0)
        self.tex_coarse.use(1)
        for v in self.vaos:
            v.render(moderngl.TRIANGLES)
        if self.samples:
            ctx.copy_framebuffer(self.resolve, self.fbo)
        data = self.resolve.read(components=3, alignment=1)
        img = np.frombuffer(data, np.uint8).reshape(self.height, self.width, 3)
        return np.ascontiguousarray(img[::-1])

    def render(self, state: FrameState) -> np.ndarray:
        img = self.render_scene(state)
        return self.overlay.apply(img, state) if self.overlay is not None else img
