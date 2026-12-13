"""
antibrow_mobile.devices — Coherent Android device corpus for AntiBrow.
======================================================================

Libreria 1 del paquete: provee filas de dispositivo COHERENTES listas para
``antibrow.persona.generate_persona(device=row, device_type="android")``.

CERO dependencias externas: solo stdlib de Python. No sabe ni le importa
donde se la usa (Flask, scripts, notebooks, tests).

Reglas de coherencia que esta DB garantiza (y `verify_fakedb.py` audita):

1. `css_w x dpr` y `css_h x dpr` multiplican al PANEL FISICO REAL del modelo
   (con el redondeo que hace Chrome: floor(panel / dpr) +- 1-2 px).
   - La DB original tenia dpr 2.4 en ~12 dispositivos -> paneles de 864x1920
     que nadie fabrica. Todos corregidos contra el panel real.
2. `build` corresponde al tag real del major de Android que declara
   (S=12 SKQ1, R=11 RKQ1, T=13 TP1A/TKQ1, U=14 UP1A/UQ1A/UKQ1...).
   - La original tenia SP1A.210812.016 (tag de Android 12) declarando 13.
3. `deviceMemory` (navigator) se reporta capped a 8 GB (spec de Chrome);
   el campo `memory` guarda la RAM fisica solo para variantes de storage.
4. UA de BROWSER reducido: `Android 10; K` + placeholder `{major}`.
   El modelo y el OS real viajan en Client Hints (uaData.model,
   uaData.platformVersion). El UA con modelo+build SOLO es legitimo en
   modo WebView (apps embebidas, p.ej. FB), que no esta sujeto a la
   reduccion UA de Chrome.
5. GPU excluida: PowerVR / "Imagination Technologies" (Helio G80/G85/G88,
   Unisoc T6xx). El propio SDK lo documenta: el challenge de Cloudflare
   nunca resuelve con ese vendor token y `sanitize_persona_gpu` lo
   reescribe a ARM dejando el par vendor/renderer incoherente.
6. Sin GPU inventada: solo se incluye un dispositivo si su SoC -> GPU
   se puede nombrar con confianza. `conf: "medium"` marca lo derivado
   (specs plausibles pero no verificadas byte a byte).

Estructura por dispositivo (compacta, se expande en `ANDROID_DEVICES`):

    (model, name, panel_w, panel_h, css_w, css_h, dpr,
     osmajors, builds, cores, memory, soc, gpu_family, gpu_model, conf)

- `builds`: build IDs REALES conocidos por (oem, android major). Un major
  sin build solo es utilizable en modo browser (el UA reducido no lleva
  build). El generador rechaza modo webview sin build.
- `avail_delta`: px de barra de sistema restados a availHeight. Patron de
  las capturas reales del SDK (Samsung 81, resto 0 con gesture nav).

Compatibilidad con la FakePhoneAPI original del proyecto FalseViews:
`FakeDevice.GenerateDevice(country, referrer)` mantiene los mismos
atributos publicos (user_agent, client_hint_brands, width, height, dpr,
model, build, android_ver, cores, memory, chrome_full, chrome_major).
Los nuevos metodos (`to_device_row`, `fingerprint`) son para el motor.
"""

from __future__ import annotations

import random
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# GPU families: blobs WebGL/WebGPU derivados de las capturas REALES que trae
# el SDK (antibrow/android_devices.py) y de knowledge de arquitectura.
# "capture" = blob copiado de una captura real; "derived" = misma familia,
# limites ajustados, flag de confianza medium.
# ---------------------------------------------------------------------------

# Tabla de params/precision WebGL comun a los blobs adreno (captura real).
_WEBGL_PARAMS_ADRENO = {
    "3379": 8192, "34024": 16384, "34047": 16, "34076": 8192, "3408": 4,
    "3410": 8, "3411": 8, "3412": 8, "3413": 8, "3414": 24, "3415": 0,
    "34921": 16, "34930": 16, "35660": 16, "35661": 48, "36347": 256,
    "36348": 31, "36349": 256,
}
_WEBGL_PARAMS_MALI = {
    "3379": 8192, "34024": 16383, "34047": 16, "34076": 8192, "3408": 4,
    "3410": 8, "3411": 8, "3412": 8, "3413": 8, "3414": 24, "3415": 0,
    "34921": 16, "34930": 16, "35660": 16, "35661": 48, "36347": 1024,
    "36348": 31, "36349": 1024,
}
# Precision: adreno captura usa [31,31,0] en vertex low; mali usa [15,14,0].
_PRECISION_ADRENO = {
    "35632-36336": [15, 15, 10], "35632-36337": [15, 15, 10],
    "35632-36338": [127, 127, 23], "35632-36339": [15, 15, 0],
    "35632-36340": [15, 15, 0], "35632-36341": [31, 31, 0],
    "35633-36336": [127, 127, 23], "35633-36337": [127, 127, 23],
    "35633-36338": [127, 127, 23], "35633-36339": [31, 31, 0],
    "35633-36340": [31, 31, 0], "35633-36341": [31, 31, 0],
}
_PRECISION_MALI = {
    "35632-36336": [15, 15, 10], "35632-36337": [15, 15, 10],
    "35632-36338": [127, 127, 23], "35632-36339": [15, 14, 0],
    "35632-36340": [15, 14, 0], "35632-36341": [31, 30, 0],
    "35633-36336": [15, 15, 10], "35633-36337": [15, 15, 10],
    "35633-36338": [127, 127, 23], "35633-36339": [15, 14, 0],
    "35633-36340": [15, 14, 0], "35633-36341": [31, 30, 0],
}
_WEBGL_EXTENSIONS_ADRENO = [
    "ANGLE_instanced_arrays", "EXT_blend_minmax", "EXT_clip_control",
    "EXT_color_buffer_half_float", "EXT_depth_clamp", "EXT_float_blend",
    "EXT_polygon_offset_clamp", "EXT_sRGB", "EXT_texture_compression_bptc",
    "EXT_texture_compression_rgtc", "EXT_texture_filter_anisotropic",
    "EXT_texture_mirror_clamp_to_edge", "OES_element_index_uint",
    "OES_fbo_render_mipmap", "OES_standard_derivatives", "OES_texture_float",
    "OES_texture_float_linear", "OES_texture_half_float",
    "OES_texture_half_float_linear", "OES_vertex_array_object",
    "WEBGL_blend_func_extended", "WEBGL_color_buffer_float",
    "WEBGL_compressed_texture_astc", "WEBGL_compressed_texture_etc",
    "WEBGL_compressed_texture_etc1", "WEBGL_compressed_texture_s3tc",
    "WEBGL_compressed_texture_s3tc_srgb", "WEBGL_debug_renderer_info",
    "WEBGL_debug_shaders", "WEBGL_depth_texture", "WEBGL_lose_context",
    "WEBGL_multi_draw",
]
_WEBGL_EXTENSIONS_MALI = [
    "ANGLE_instanced_arrays", "EXT_blend_minmax", "EXT_color_buffer_half_float",
    "EXT_float_blend", "EXT_polygon_offset_clamp", "EXT_sRGB",
    "EXT_texture_filter_anisotropic", "OES_element_index_uint",
    "OES_fbo_render_mipmap", "OES_standard_derivatives", "OES_texture_float",
    "OES_texture_float_linear", "OES_texture_half_float",
    "OES_texture_half_float_linear", "OES_vertex_array_object",
    "WEBGL_color_buffer_float", "WEBGL_compressed_texture_astc",
    "WEBGL_compressed_texture_etc", "WEBGL_compressed_texture_etc1",
    "WEBGL_debug_renderer_info", "WEBGL_debug_shaders", "WEBGL_depth_texture",
    "WEBGL_lose_context", "WEBGL_multi_draw",
]

# Features WebGPU por familia (de las capturas reales del SDK).
_WEBGPU_FEATURES_ADRENO7 = [
    "clip-distances", "core-features-and-limits", "depth-clip-control",
    "depth32float-stencil8", "dual-source-blending", "float32-blendable",
    "indirect-first-instance", "primitive-index", "rg11b10ufloat-renderable",
    "shader-f16", "subgroups", "texture-component-swizzle",
    "texture-compression-astc", "texture-compression-astc-sliced-3d",
    "texture-compression-bc", "texture-compression-bc-sliced-3d",
    "texture-compression-etc2", "texture-formats-tier1",
    "texture-formats-tier2", "timestamp-query",
]
_WEBGPU_FEATURES_ADRENO8 = [
    "bgra8unorm-storage", "clip-distances", "core-features-and-limits",
    "depth-clip-control", "depth32float-stencil8", "dual-source-blending",
    "float32-blendable", "float32-filterable", "indirect-first-instance",
    "primitive-index", "rg11b10ufloat-renderable", "shader-f16",
    "subgroup-size-control", "subgroups", "texture-component-swizzle",
    "texture-compression-astc", "texture-compression-astc-sliced-3d",
    "texture-compression-bc", "texture-compression-bc-sliced-3d",
    "texture-compression-etc2", "texture-formats-tier1",
    "texture-formats-tier2", "timestamp-query",
]
_WEBGPU_FEATURES_MALI_BIFROST = [
    "bgra8unorm-storage", "core-features-and-limits", "depth32float-stencil8",
    "dual-source-blending", "float32-filterable", "indirect-first-instance",
    "primitive-index", "rg11b10ufloat-renderable", "shader-f16", "subgroups",
    "texture-component-swizzle", "texture-compression-astc",
    "texture-compression-astc-sliced-3d", "texture-compression-etc2",
    "texture-formats-tier1", "texture-formats-tier2", "timestamp-query",
]
_WEBGPU_FEATURES_MALI_VALHALL = [
    "bgra8unorm-storage", "core-features-and-limits", "depth-clip-control",
    "depth32float-stencil8", "dual-source-blending", "float32-blendable",
    "float32-filterable", "indirect-first-instance", "primitive-index",
    "rg11b10ufloat-renderable", "shader-f16", "subgroups",
    "texture-component-swizzle", "texture-compression-astc",
    "texture-compression-astc-sliced-3d", "texture-compression-etc2",
    "texture-formats-tier1", "texture-formats-tier2", "timestamp-query",
]

# Limits WebGPU: la captura adreno usa workgroup 1024 / storage 2^31;
# la captura mali usa 256 / 2^31-4 (el -4 es un detalle de la captura real).
_WEBGPU_LIMITS_ADRENO = {
    "maxBindGroups": 4, "maxBindGroupsPlusVertexBuffers": 24,
    "maxBindingsPerBindGroup": 1000, "maxBufferSize": 2147483648,
    "maxColorAttachmentBytesPerSample": 128, "maxColorAttachments": 8,
    "maxComputeInvocationsPerWorkgroup": 1024,
    "maxComputeWorkgroupSizeX": 1024, "maxComputeWorkgroupSizeY": 1024,
    "maxComputeWorkgroupSizeZ": 64, "maxComputeWorkgroupStorageSize": 32768,
    "maxComputeWorkgroupsPerDimension": 65535,
    "maxDynamicStorageBuffersPerPipelineLayout": 8,
    "maxDynamicUniformBuffersPerPipelineLayout": 10, "maxImmediateSize": 64,
    "maxInterStageShaderVariables": 16,
    "maxSampledTexturesPerShaderStage": 48, "maxSamplersPerShaderStage": 16,
    "maxStorageBufferBindingSize": 2147483648,
    "maxStorageBuffersInFragmentStage": 16,
    "maxStorageBuffersInVertexStage": 16,
    "maxStorageBuffersPerShaderStage": 16,
    "maxStorageTexturesInFragmentStage": 8,
    "maxStorageTexturesInVertexStage": 8,
    "maxStorageTexturesPerShaderStage": 8, "maxTextureArrayLayers": 2048,
    "maxTextureDimension1D": 16384, "maxTextureDimension2D": 16384,
    "maxTextureDimension3D": 2048, "maxUniformBufferBindingSize": 65536,
    "maxUniformBuffersPerShaderStage": 12, "maxVertexAttributes": 30,
    "maxVertexBufferArrayStride": 2048, "maxVertexBuffers": 8,
    "minStorageBufferOffsetAlignment": 256,
    "minUniformBufferOffsetAlignment": 256,
}
_WEBGPU_LIMITS_MALI = {
    "maxBindGroups": 4, "maxBindGroupsPlusVertexBuffers": 24,
    "maxBindingsPerBindGroup": 1000, "maxBufferSize": 2147483648,
    "maxColorAttachmentBytesPerSample": 128, "maxColorAttachments": 8,
    "maxComputeInvocationsPerWorkgroup": 256,
    "maxComputeWorkgroupSizeX": 256, "maxComputeWorkgroupSizeY": 256,
    "maxComputeWorkgroupSizeZ": 64, "maxComputeWorkgroupStorageSize": 32768,
    "maxComputeWorkgroupsPerDimension": 65535,
    "maxDynamicStorageBuffersPerPipelineLayout": 8,
    "maxDynamicUniformBuffersPerPipelineLayout": 10, "maxImmediateSize": 64,
    "maxInterStageShaderVariables": 28,
    "maxSampledTexturesPerShaderStage": 48, "maxSamplersPerShaderStage": 16,
    "maxStorageBufferBindingSize": 2147483644,
    "maxStorageBuffersInFragmentStage": 16,
    "maxStorageBuffersInVertexStage": 16,
    "maxStorageBuffersPerShaderStage": 16,
    "maxStorageTexturesInFragmentStage": 8,
    "maxStorageTexturesInVertexStage": 8,
    "maxStorageTexturesPerShaderStage": 8, "maxTextureArrayLayers": 2048,
    "maxTextureDimension1D": 16384, "maxTextureDimension2D": 16384,
    "maxTextureDimension3D": 2048, "maxUniformBufferBindingSize": 65536,
    "maxUniformBuffersPerShaderStage": 12, "maxVertexAttributes": 30,
    "maxVertexBufferArrayStride": 2048, "maxVertexBuffers": 8,
    "minStorageBufferOffsetAlignment": 256,
    "minUniformBufferOffsetAlignment": 256,
}


def _webgl_blob(params, precision, extensions, vendor, renderer):
    return {
        "extensions": list(extensions),
        "params": dict(params),
        "shaderPrecision": {k: list(v) for k, v in precision.items()},
        "shadingLanguageVersion": (
            "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)"),
        "shadingLanguageVersion2": (
            "WebGL GLSL ES 3.00 (OpenGL ES GLSL ES 3.0 Chromium)"),
        "unmaskedRenderer": renderer,
        "unmaskedVendor": vendor,
        "version": "WebGL 1.0 (OpenGL ES 2.0 Chromium)",
        "version2": "WebGL 2.0 (OpenGL ES 3.0 Chromium)",
    }


def _webgpu_blob(architecture, vendor, features, limits, sub_min, sub_max):
    return {
        "architecture": architecture,
        "features": list(features),
        "limits": dict(limits),
        "subgroupMaxSize": sub_max,
        "subgroupMinSize": sub_min,
        "vendor": vendor,
    }


def _adreno_blob(renderer_model: str, sub_min: int, sub_max: int,
                 features: Sequence[str], is8: bool) -> Tuple[Dict, Dict]:
    # renderer_model llega como display name completo ("Adreno (TM) 740"):
    # no se vuelve a prefijar — el bug de doblado lo pesca el auditor.
    vendor = "Google Inc. (Qualcomm)"
    renderer = "ANGLE (Qualcomm, {0}, OpenGL ES 3.2)".format(renderer_model)
    webgl = _webgl_blob(_WEBGL_PARAMS_ADRENO, _PRECISION_ADRENO,
                        _WEBGL_EXTENSIONS_ADRENO, vendor, renderer)
    webgpu = _webgpu_blob(
        "adreno-8xx" if is8 else "adreno-7xx", "qualcomm",
        features, _WEBGPU_LIMITS_ADRENO, sub_min, sub_max)
    return webgl, webgpu


def _mali_blob(renderer_model: str, architecture: str,
               features: Sequence[str], sub_min: int = 8, sub_max: int = 8,
               inter_stage: int = 28) -> Tuple[Dict, Dict]:
    vendor = "Google Inc. (ARM)"
    # Immortalis es linea propia de ARM: el driver la reporta sin prefijo
    # ("Immortalis-G715"); los Mali-Gxx si llevan "Mali-".
    display = renderer_model if renderer_model.lower().startswith("immortalis") \
        else "Mali-{0}".format(renderer_model)
    renderer = "ANGLE (ARM, {0}, OpenGL ES 3.2)".format(display)
    webgl = _webgl_blob(_WEBGL_PARAMS_MALI, _PRECISION_MALI,
                        _WEBGL_EXTENSIONS_MALI, vendor, renderer)
    webgpu = _webgpu_blob(architecture, "arm", features, _WEBGPU_LIMITS_MALI,
                          sub_min, sub_max)
    return webgl, webgpu


def _xclipse_blob(renderer_model: str, architecture: str) -> Tuple[Dict, Dict]:
    """Exynos (Samsung LSI). Derivado del patron ANGLE de las capturas;
    limits alineados a adreno (RDNA mobile) — confianza medium."""
    vendor = "Google Inc. (Samsung)"
    renderer = "ANGLE (Samsung, {0}, OpenGL ES 3.2)".format(renderer_model)
    webgl = _webgl_blob(_WEBGL_PARAMS_ADRENO, _PRECISION_ADRENO,
                        _WEBGL_EXTENSIONS_ADRENO, vendor, renderer)
    webgpu = _webgpu_blob(architecture, "samsung",
                          _WEBGPU_FEATURES_ADRENO7, _WEBGPU_LIMITS_ADRENO,
                          64, 64)
    return webgl, webgpu


#: family -> builder(renderer_model) -> (webgl_blob, webgpu_blob)
GPU_FAMILIES: Dict[str, Any] = {
    # Adreno 7xx: captura real del SDK (Adreno 740, S23U). Subgroups 64-128.
    "adreno7": lambda m: _adreno_blob(m, 64, 128, _WEBGPU_FEATURES_ADRENO7, False),
    # Adreno 8xx: captura real del SDK (Adreno 830, S25U). Subgroups 64.
    "adreno8": lambda m: _adreno_blob(m, 64, 64, _WEBGPU_FEATURES_ADRENO8, True),
    # Adreno 6xx: derivado del 7xx (subgroups 64, sin size-control).
    "adreno6": lambda m: _adreno_blob(m, 64, 64, _WEBGPU_FEATURES_ADRENO7, False),
    # Mali bifrost: captura real del SDK (Mali-G52 MC2, moto g05).
    "mali_bifrost": lambda m: _mali_blob(m, "bifrost", _WEBGPU_FEATURES_MALI_BIFROST),
    # Mali valhall (G57/G68/G610/G710/G715/Immortalis): derivado del bifrost.
    "mali_valhall": lambda m: _mali_blob(m, "valhall", _WEBGPU_FEATURES_MALI_VALHALL, 8, 16),
    # Mali-G78 (Exynos 2100): valhall.
    "mali_g78": lambda m: _mali_blob(m, "valhall", _WEBGPU_FEATURES_MALI_VALHALL, 16, 16),
    # Xclipse (Exynos 2200/2400/1480): Samsung LSI RDNA.
    "xclipse9": lambda m: _xclipse_blob(m, ""),
    "xclipse5": lambda m: _xclipse_blob(m, ""),
}

#: Fonts: la lista de las capturas reales del SDK (Chrome Android resuelve
#: genericos a Roboto/Noto; inventar "SamsungOne" aqui seria incoherente).
CAPTURED_FONTS: List[str] = [
    "Arial", "Baskerville", "Courier New", "Georgia", "Helvetica", "Monaco",
    "Palatino", "Tahoma", "Times New Roman", "Verdana",
]

# ---------------------------------------------------------------------------
# Device DB (compacta). Ver cabecera del archivo para el contrato.
# model = Sec-CH-UA-Model exacto. builds solo donde hay build REAL conocido;
# majors sin build -> browser-only.
# ---------------------------------------------------------------------------

_RAW_DEVICES: List[Tuple] = [
    # ================= SAMSUNG =================
    # (model, name, pw, ph, cw, ch, dpr, osmajors, builds, cores, mem, soc, gpu_family, gpu_model, conf)
    ("SM-S938B", "Galaxy S25 Ultra", 1440, 3120, 384, 832, 3.75, (15, 16), {}, 8, 12, "Snapdragon 8 Elite", "adreno8", "Adreno (TM) 830", "high"),
    ("SM-S936B", "Galaxy S25+", 1080, 2340, 360, 780, 3.0, (15, 16), {}, 8, 12, "Snapdragon 8 Elite", "adreno8", "Adreno (TM) 830", "high"),
    ("SM-S931B", "Galaxy S25", 1080, 2340, 360, 780, 3.0, (15, 16), {}, 8, 12, "Snapdragon 8 Elite", "adreno8", "Adreno (TM) 830", "high"),
    ("SM-S928B", "Galaxy S24 Ultra", 1440, 3120, 384, 832, 3.75, (14, 15, 16), {14: "UP1A.231005.007"}, 8, 12, "Exynos 2400", "xclipse9", "Xclipse 940", "high"),
    ("SM-S926B", "Galaxy S24+", 1440, 3120, 384, 832, 3.75, (14, 15, 16), {14: "UP1A.231005.007"}, 8, 12, "Exynos 2400", "xclipse9", "Xclipse 940", "high"),
    ("SM-S921B", "Galaxy S24", 1080, 2340, 360, 780, 3.0, (14, 15, 16), {14: "UP1A.231005.007"}, 8, 8, "Exynos 2400e", "xclipse9", "Xclipse 940", "high"),
    ("SM-S918B", "Galaxy S23 Ultra", 1440, 3088, 384, 823, 3.75, (13, 14, 15), {13: "TP1A.220624.014", 14: "UP1A.231005.007"}, 8, 12, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    ("SM-S916B", "Galaxy S23+", 1080, 2340, 360, 780, 3.0, (13, 14, 15), {13: "TP1A.220624.014", 14: "UP1A.231005.007"}, 8, 8, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    ("SM-S911B", "Galaxy S23", 1080, 2340, 360, 780, 3.0, (13, 14, 15), {13: "TP1A.220624.014", 14: "UP1A.231005.007"}, 8, 8, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    ("SM-S711B", "Galaxy S23 FE", 1080, 2340, 360, 780, 3.0, (13, 14, 15), {13: "TP1A.220624.014"}, 8, 8, "Snapdragon 8 Gen 1", "adreno7", "Adreno (TM) 730", "high"),
    ("SM-S908B", "Galaxy S22 Ultra", 1440, 3088, 384, 823, 3.75, (12, 13, 14), {12: "SP1A.210812.016", 13: "TP1A.220624.014", 14: "UP1A.231005.007"}, 8, 12, "Exynos 2200", "xclipse9", "Xclipse 920", "high"),
    ("SM-S906B", "Galaxy S22+", 1080, 2340, 360, 780, 3.0, (12, 13, 14), {12: "SP1A.210812.016", 13: "TP1A.220624.014"}, 8, 8, "Exynos 2200", "xclipse9", "Xclipse 920", "high"),
    ("SM-S901B", "Galaxy S22", 1080, 2340, 360, 780, 3.0, (12, 13, 14), {12: "SP1A.210812.016", 13: "TP1A.220624.014"}, 8, 8, "Exynos 2200", "xclipse9", "Xclipse 920", "high"),
    ("SM-G998B", "Galaxy S21 Ultra", 1440, 3200, 384, 853, 3.75, (11, 12, 13, 14), {13: "TP1A.220624.014", 14: "UP1A.231005.007"}, 8, 12, "Exynos 2100", "mali_g78", "G78 MC14", "high"),
    ("SM-G996B", "Galaxy S21+ 5G", 1080, 2400, 360, 800, 3.0, (11, 12, 13, 14), {13: "TP1A.220624.014"}, 8, 8, "Exynos 2100", "mali_g78", "G78 MC14", "high"),
    ("SM-G991B", "Galaxy S21 5G", 1080, 2400, 360, 800, 3.0, (11, 12, 13, 14), {13: "TP1A.220624.014"}, 8, 8, "Exynos 2100", "mali_g78", "G78 MC14", "high"),
    ("SM-G990B", "Galaxy S21 FE 5G", 1080, 2340, 360, 780, 3.0, (12, 13, 14), {13: "TP1A.220624.014"}, 8, 6, "Snapdragon 888", "adreno6", "Adreno (TM) 660", "high"),
    ("SM-G781B", "Galaxy S20 FE 5G", 1080, 2340, 360, 780, 3.0, (10, 11, 12, 13), {13: "TP1A.220624.014"}, 8, 6, "Snapdragon 865", "adreno6", "Adreno (TM) 650", "high"),
    ("SM-F946B", "Galaxy Z Fold5", 1080, 2376, 360, 792, 3.0, (13, 14, 15), {13: "TP1A.220624.014", 14: "UP1A.231005.007"}, 8, 12, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "medium"),
    ("SM-F731B", "Galaxy Z Flip5", 1080, 2640, 360, 880, 3.0, (13, 14, 15), {13: "TP1A.220624.014", 14: "UP1A.231005.007"}, 8, 8, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "medium"),
    ("SM-F936B", "Galaxy Z Fold4", 1080, 2376, 360, 792, 3.0, (12, 13, 14), {12: "SP1A.210812.016", 13: "TP1A.220624.014"}, 8, 12, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "medium"),
    ("SM-F721B", "Galaxy Z Flip4", 1080, 2640, 360, 880, 3.0, (12, 13, 14), {12: "SP1A.210812.016", 13: "TP1A.220624.014"}, 8, 8, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "medium"),
    ("SM-A556B", "Galaxy A55 5G", 1080, 2340, 360, 780, 3.0, (14, 15), {14: "UP1A.231005.007"}, 8, 8, "Exynos 1480", "xclipse5", "Xclipse 540", "high"),
    ("SM-A546B", "Galaxy A54 5G", 1080, 2340, 360, 780, 3.0, (13, 14, 15), {13: "TP1A.220624.014", 14: "UP1A.231005.007"}, 8, 8, "Exynos 1380", "mali_valhall", "G68 MC4", "high"),
    ("SM-A536B", "Galaxy A53 5G", 1080, 2340, 360, 780, 3.0, (12, 13, 14), {12: "SP1A.210812.016", 13: "TP1A.220624.014"}, 8, 6, "Exynos 1280", "mali_valhall", "G68 MC4", "high"),
    ("SM-A528B", "Galaxy A52s 5G", 1080, 2400, 360, 800, 3.0, (11, 12, 13), {12: "SP1A.210812.016", 13: "TP1A.220624.014"}, 8, 6, "Snapdragon 750G", "adreno6", "Adreno (TM) 619", "high"),
    ("SM-A356B", "Galaxy A35 5G", 1080, 2340, 360, 780, 3.0, (14, 15), {14: "UP1A.231005.007"}, 8, 6, "Exynos 1380", "mali_valhall", "G68 MC4", "high"),
    ("SM-A346B", "Galaxy A34 5G", 1080, 2400, 360, 800, 3.0, (13, 14), {13: "TP1A.220624.014"}, 8, 6, "Dimensity 1080", "mali_valhall", "G68 MC9", "medium"),
    ("SM-A336B", "Galaxy A33 5G", 1080, 2400, 360, 800, 3.0, (12, 13, 14), {12: "SP1A.210812.016", 13: "TP1A.220624.014"}, 8, 6, "Exynos 1280", "mali_valhall", "G68 MC4", "high"),
    ("SM-A256B", "Galaxy A25 5G", 1080, 2340, 360, 780, 3.0, (14, 15), {14: "UP1A.231005.007"}, 8, 6, "Exynos 1330", "mali_valhall", "G68 MC2", "high"),
    ("SM-A245F", "Galaxy A24", 1080, 2400, 360, 800, 3.0, (13, 14), {13: "TP1A.220624.014"}, 8, 6, "Helio G99", "mali_valhall", "G57 MC2", "medium"),
    ("SM-A156B", "Galaxy A15", 720, 1600, 360, 800, 2.0, (14, 15), {14: "UP1A.231005.007"}, 8, 4, "Dimensity 6100+", "mali_valhall", "G57 MC2", "medium"),
    ("SM-A146B", "Galaxy A14 5G", 720, 1600, 360, 800, 2.0, (13, 14), {13: "TP1A.220624.014"}, 8, 4, "Exynos 1330", "mali_valhall", "G68 MC2", "high"),
    ("SM-A145F", "Galaxy A14", 720, 1600, 360, 800, 2.0, (13,), {13: "TP1A.220624.014"}, 8, 4, "Helio G80", "mali_bifrost", "G52 MC2", "high"),
    ("SM-A137F", "Galaxy A13", 720, 1600, 360, 800, 2.0, (12, 13), {12: "SP1A.210812.016", 13: "TP1A.220624.014"}, 8, 4, "Exynos 850", "mali_bifrost", "G52 MC1", "high"),
    ("SM-A057G", "Galaxy A05s", 720, 1600, 360, 800, 2.0, (13, 14), {13: "TP1A.220624.014"}, 8, 4, "Snapdragon 680", "adreno6", "Adreno (TM) 610", "high"),
    ("SM-M546B", "Galaxy M54 5G", 1080, 2340, 360, 780, 3.0, (13, 14), {13: "TP1A.220624.014"}, 8, 8, "Exynos 1380", "mali_valhall", "G68 MC4", "high"),
    ("SM-M346B", "Galaxy M34 5G", 1080, 2340, 360, 780, 3.0, (13, 14), {13: "TP1A.220624.014"}, 8, 6, "Exynos 1280", "mali_valhall", "G68 MC4", "high"),
    # ================= GOOGLE PIXEL =================
    ("Pixel 8 Pro", "Pixel 8 Pro", 1344, 2992, 384, 854, 3.5, (14, 15, 16), {14: "UQ1A.240205.004"}, 8, 12, "Tensor G3", "mali_valhall", "G715 MC10", "high"),
    ("Pixel 8", "Pixel 8", 1080, 2400, 412, 915, 2.625, (14, 15, 16), {14: "UQ1A.240205.004"}, 8, 8, "Tensor G3", "mali_valhall", "G715 MC10", "high"),
    ("Pixel 8a", "Pixel 8a", 1080, 2400, 412, 915, 2.625, (14, 15, 16), {14: "UD2A.240505.001"}, 8, 8, "Tensor G3", "mali_valhall", "G715 MC7", "high"),
    ("Pixel Fold", "Pixel Fold", 1080, 2092, 412, 797, 2.625, (14, 15, 16), {14: "UQ1A.240205.002"}, 8, 12, "Tensor G3", "mali_valhall", "G715 MC10", "medium"),
    ("Pixel 7 Pro", "Pixel 7 Pro", 1440, 3120, 412, 892, 3.5, (13, 14, 15), {14: "UQ1A.240205.002"}, 8, 12, "Tensor G2", "mali_valhall", "G710 MC10", "high"),
    ("Pixel 7", "Pixel 7", 1080, 2400, 412, 915, 2.625, (13, 14, 15), {14: "UQ1A.240205.002"}, 8, 8, "Tensor G2", "mali_valhall", "G710 MC10", "high"),
    ("Pixel 7a", "Pixel 7a", 1080, 2400, 412, 915, 2.625, (13, 14, 15), {14: "UQ1A.240205.002"}, 8, 8, "Tensor G2", "mali_valhall", "G710 MC7", "high"),
    ("Pixel 6 Pro", "Pixel 6 Pro", 1440, 3120, 412, 892, 3.5, (12, 13, 14), {13: "TQ3A.230901.001"}, 8, 12, "Tensor", "mali_g78", "G78 MC20", "high"),
    ("Pixel 6", "Pixel 6", 1080, 2400, 412, 915, 2.625, (12, 13, 14), {13: "TQ3A.230805.001"}, 8, 8, "Tensor", "mali_g78", "G78 MC20", "high"),
    ("Pixel 6a", "Pixel 6a", 1080, 2400, 412, 915, 2.625, (12, 13, 14), {13: "TQ3A.230805.001"}, 8, 6, "Tensor", "mali_g78", "G78 MC20", "high"),
    ("Pixel 5", "Pixel 5", 1080, 2340, 393, 851, 2.75, (11, 12, 13), {13: "TQ3A.230805.001"}, 8, 8, "Snapdragon 765G", "adreno6", "Adreno (TM) 620", "high"),
    ("Pixel 4a (5G)", "Pixel 4a (5G)", 1080, 2340, 393, 851, 2.75, (11, 12, 13), {13: "TQ3A.230805.001"}, 8, 6, "Snapdragon 765G", "adreno6", "Adreno (TM) 620", "high"),
    # ================= XIAOMI / REDMI / POCO =================
    ("24030PN60G", "Xiaomi 14 Ultra", 1440, 3200, 412, 915, 3.5, (14, 15, 16), {14: "UKQ1.230917.001"}, 8, 16, "Snapdragon 8 Gen 3", "adreno7", "Adreno (TM) 750", "high"),
    ("23116PN5BC", "Xiaomi 14 Pro", 1440, 3200, 412, 915, 3.5, (14, 15, 16), {14: "UKQ1.230917.001"}, 8, 12, "Snapdragon 8 Gen 3", "adreno7", "Adreno (TM) 750", "high"),
    ("23127PN0CG", "Xiaomi 14", 1200, 2670, 400, 890, 3.0, (14, 15, 16), {14: "UKQ1.230917.001"}, 8, 12, "Snapdragon 8 Gen 3", "adreno7", "Adreno (TM) 750", "medium"),
    ("2304FPN6DC", "Xiaomi 13 Ultra", 1440, 3200, 412, 915, 3.5, (13, 14, 15), {13: "TKQ1.221114.001", 14: "UKQ1.230917.001"}, 8, 16, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    ("2210132G", "Xiaomi 13 Pro", 1440, 3200, 412, 915, 3.5, (13, 14, 15), {13: "TKQ1.221114.001", 14: "UKQ1.230804.001"}, 8, 12, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    ("2211133G", "Xiaomi 13", 1080, 2400, 360, 800, 3.0, (12, 13, 14), {13: "TKQ1.221114.001", 14: "UKQ1.230804.001"}, 8, 8, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    ("23078PND5G", "Xiaomi 13T Pro", 1220, 2712, 407, 904, 3.0, (13, 14), {14: "UKQ1.231003.002"}, 8, 12, "Dimensity 9200+", "mali_valhall", "Immortalis-G715 MC11", "medium"),
    ("23090RA98G", "Redmi Note 13 Pro+ 5G", 1220, 2712, 407, 904, 3.0, (13, 14), {13: "TP1A.220624.014", 14: "UKQ1.230917.001"}, 8, 12, "Snapdragon 7s Gen 2", "adreno7", "Adreno (TM) 710", "medium"),
    ("2312DRA50G", "Redmi Note 13 Pro 4G", 1080, 2400, 360, 800, 3.0, (13, 14), {13: "TP1A.220624.014", 14: "UKQ1.230917.001"}, 8, 8, "Helio G99 Ultra", "mali_valhall", "G57 MC2", "medium"),
    ("2312DRAABG", "Redmi Note 13 4G", 720, 1600, 360, 800, 2.0, (13, 14), {13: "TP1A.220624.014", 14: "UKQ1.230917.001"}, 8, 8, "Snapdragon 685", "adreno6", "Adreno (TM) 610", "medium"),
    ("22101316UG", "Redmi Note 12 Pro+ 5G", 1080, 2400, 360, 800, 3.0, (12, 13), {13: "TP1A.220624.014"}, 8, 12, "Dimensity 1080", "mali_valhall", "G68 MC9", "high"),
    ("22101316G", "Redmi Note 12 Pro 5G", 1080, 2400, 360, 800, 3.0, (12, 13), {13: "TP1A.220624.014"}, 8, 8, "Dimensity 1080", "mali_valhall", "G68 MC9", "medium"),
    ("23021RAAEG", "Redmi Note 12 4G", 720, 1600, 360, 800, 2.0, (13,), {13: "TKQ1.221114.001"}, 8, 4, "Snapdragon 685", "adreno6", "Adreno (TM) 610", "high"),
    ("2201116SG", "Redmi Note 11 Pro 5G", 1080, 2400, 360, 800, 3.0, (11, 12, 13), {11: "RKQ1.211001.001", 12: "SKQ1.211019.001"}, 8, 6, "Snapdragon 695", "adreno6", "Adreno (TM) 619", "high"),
    ("2201117TY", "Redmi Note 11", 720, 1600, 360, 800, 2.0, (11, 12), {11: "RKQ1.211001.001", 12: "SKQ1.211019.001"}, 8, 4, "Snapdragon 680", "adreno6", "Adreno (TM) 610", "high"),
    ("220333QAG", "Redmi 10C", 720, 1650, 360, 825, 2.0, (11, 12, 13), {12: "SKQ1.211019.001", 13: "TP1A.220624.014"}, 8, 4, "Snapdragon 680", "adreno6", "Adreno (TM) 610", "high"),
    ("24053PY09G", "POCO F6", 1200, 2712, 400, 904, 3.0, (14, 15), {14: "UKQ1.230917.001"}, 8, 12, "Snapdragon 8s Gen 3", "adreno7", "Adreno (TM) 735", "medium"),
    ("23049PCD8G", "POCO F5", 1080, 2400, 360, 800, 3.0, (12, 13, 14), {13: "TKQ1.221114.001", 14: "UKQ1.230917.001"}, 8, 8, "Snapdragon 7+ Gen 2", "adreno7", "Adreno (TM) 725", "medium"),
    ("2311DRK48G", "POCO X6 Pro 5G", 1220, 2712, 407, 904, 3.0, (13, 14), {14: "UKQ1.230917.001"}, 8, 12, "Dimensity 8300 Ultra", "mali_valhall", "G615 MC6", "medium"),
    ("22101320G", "POCO X5 Pro 5G", 1080, 2400, 360, 800, 3.0, (12, 13), {13: "TKQ1.221013.002"}, 8, 6, "Snapdragon 778G", "adreno6", "Adreno (TM) 642L", "high"),
    ("2312FPCA6G", "POCO M6 Pro", 1080, 2400, 360, 800, 3.0, (13, 14), {13: "TP1A.220624.014"}, 8, 8, "Helio G99 Ultra", "mali_valhall", "G57 MC2", "medium"),
    # ================= ONEPLUS =================
    ("CPH2581", "OnePlus 12", 1440, 3168, 412, 905, 3.5, (14, 15, 16), {14: "UKQ1.230924.001"}, 8, 16, "Snapdragon 8 Gen 3", "adreno7", "Adreno (TM) 750", "high"),
    ("CPH2609", "OnePlus 12R", 1241, 2772, 413, 924, 3.0, (14, 15), {14: "UKQ1.230924.001"}, 8, 16, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "medium"),
    ("CPH2449", "OnePlus 11 5G", 1440, 3216, 412, 919, 3.5, (13, 14, 15), {13: "TP1A.220905.001", 14: "UQ1A.240105.004"}, 8, 16, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    ("CPH2487", "OnePlus 11R 5G", 1440, 3216, 412, 919, 3.5, (13, 14), {13: "TP1A.220905.001"}, 8, 8, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "high"),
    ("NE2213", "OnePlus 10 Pro 5G", 1440, 3216, 412, 919, 3.5, (12, 13), {13: "TKQ1.221114.001"}, 8, 12, "Snapdragon 8 Gen 1", "adreno7", "Adreno (TM) 730", "high"),
    ("CPH2415", "OnePlus 10T 5G", 1080, 2412, 360, 804, 3.0, (12, 13), {13: "TKQ1.221114.001"}, 8, 16, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "high"),
    ("LE2123", "OnePlus 9 Pro 5G", 1440, 3216, 412, 919, 3.5, (11, 12, 13), {12: "SKQ1.211019.001"}, 8, 12, "Snapdragon 888", "adreno6", "Adreno (TM) 660", "high"),
    ("CPH2493", "OnePlus Nord 3 5G", 1240, 2772, 412, 924, 3.0, (13, 14), {13: "TP1A.220905.001"}, 8, 16, "Dimensity 9000", "mali_valhall", "G710 MC10", "medium"),
    ("CPH2467", "OnePlus Nord CE 3 Lite 5G", 720, 1600, 360, 800, 2.0, (13, 14), {13: "TP1A.220624.014"}, 8, 8, "Snapdragon 695", "adreno6", "Adreno (TM) 619", "high"),
    # ================= MOTOROLA =================
    ("XT2301-4", "Motorola Edge 40 Pro", 1080, 2400, 360, 800, 3.0, (13, 14, 15), {13: "T1T33.73-23", 14: "U1TR34.8-30-7"}, 8, 12, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "medium"),
    ("motorola edge 40", "Motorola Edge 40", 1080, 2400, 360, 800, 3.0, (13, 14), {13: "T1TLS33.3-85-4"}, 8, 8, "Dimensity 8020", "mali_valhall", "G610 MC6", "medium"),
    ("XT2241-2", "Motorola Edge 30 Ultra", 1080, 2400, 360, 800, 3.0, (12, 13), {12: "S1SQ33.73-23-2"}, 8, 12, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "medium"),
    ("XT2321-3", "Motorola Razr 40 Ultra", 1080, 2640, 360, 880, 3.0, (13, 14), {13: "T2TZ33.18-75-4"}, 8, 8, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "medium"),
    ("motorola edge 30 fusion", "Motorola Edge 30 Fusion", 1080, 2400, 360, 800, 3.0, (12, 13), {12: "S1SQ33.73-23-2"}, 8, 8, "Snapdragon 888", "adreno6", "Adreno (TM) 660", "medium"),
    ("moto g84 5G", "Motorola Moto G84 5G", 1080, 2400, 360, 800, 3.0, (13, 14), {13: "T3SC33.16-56-1"}, 8, 12, "Snapdragon 695", "adreno6", "Adreno (TM) 619", "high"),
    ("XT2237-1", "Motorola Moto G73 5G", 1080, 2400, 360, 800, 3.0, (13,), {13: "T1TN33.28-40"}, 8, 8, "Snapdragon 695", "adreno6", "Adreno (TM) 619", "high"),
    ("XT2225-1", "Motorola Moto G82 5G", 1080, 2400, 360, 800, 3.0, (12, 13), {12: "S1SUS32.73-112-2"}, 8, 6, "Snapdragon 695", "adreno6", "Adreno (TM) 619", "high"),
    # ================= REALME =================
    ("RMX3741", "Realme 11 Pro+ 5G", 1080, 2412, 360, 804, 3.0, (13, 14), {13: "TP1A.220624.014"}, 8, 12, "Snapdragon 695", "adreno6", "Adreno (TM) 619", "high"),
    ("RMX3771", "Realme 11 Pro 5G", 1080, 2412, 360, 804, 3.0, (13, 14), {13: "TP1A.220624.014"}, 8, 8, "Snapdragon 695", "adreno6", "Adreno (TM) 619", "high"),
    ("RMX3780", "Realme GT 5", 1240, 2772, 412, 924, 3.0, (13, 14), {13: "TP1A.220624.014"}, 8, 12, "Dimensity 9200+", "mali_valhall", "Immortalis-G715 MC11", "medium"),
    ("RMX3709", "Realme GT 3", 1240, 2772, 412, 924, 3.0, (13,), {13: "TP1A.220624.014"}, 8, 16, "Dimensity 9200+", "mali_valhall", "Immortalis-G715 MC11", "medium"),
    ("RMX3301", "Realme GT 2 Pro", 1440, 3216, 412, 919, 3.5, (12, 13), {12: "SKQ1.211019.001", 13: "TKQ1.221114.001"}, 8, 12, "Snapdragon 8 Gen 1", "adreno7", "Adreno (TM) 730", "high"),
    ("RMX3830", "Realme C67", 720, 1600, 360, 800, 2.0, (14,), {14: "UP1A.231005.007"}, 8, 8, "Snapdragon 685", "adreno6", "Adreno (TM) 610", "medium"),
    # ================= OPPO =================
    ("PHY110", "OPPO Find X7 Ultra", 1440, 3168, 412, 905, 3.5, (14, 15), {14: "UP1A.231005.007"}, 8, 16, "Snapdragon 8 Gen 3", "adreno7", "Adreno (TM) 750", "medium"),
    ("PGEM10", "OPPO Find X6 Pro", 1440, 3168, 412, 905, 3.5, (13, 14, 15), {13: "TP1A.220905.001"}, 8, 16, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "medium"),
    ("CPH2437", "OPPO Find N2 Flip", 1080, 2520, 360, 840, 3.0, (12, 13), {13: "TP1A.220905.001"}, 8, 8, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "medium"),
    ("CPH2557", "OPPO A79 5G", 720, 1612, 360, 806, 2.0, (13, 14), {13: "TP1A.220624.014"}, 8, 8, "Dimensity 700", "mali_valhall", "G57 MC2", "medium"),
    ("CPH2565", "OPPO A78", 720, 1612, 360, 806, 2.0, (13,), {13: "TP1A.220624.014"}, 8, 8, "Snapdragon 680", "adreno6", "Adreno (TM) 610", "medium"),
    # ================= VIVO / IQOO =================
    ("V2324A", "Vivo X100 Pro", 1260, 2800, 420, 933, 3.0, (14,), {14: "UP1A.231005.007"}, 8, 16, "Dimensity 9300", "mali_valhall", "Immortalis-G720 MC12", "medium"),
    ("V2219", "Vivo X90 Pro", 1260, 2800, 420, 933, 3.0, (13, 14), {13: "TP1A.220624.014"}, 8, 12, "Dimensity 9200", "mali_valhall", "Immortalis-G715 MC11", "medium"),
    ("I2220", "iQOO 12", 1260, 2800, 420, 933, 3.0, (14, 15), {14: "UP1A.231005.007"}, 8, 16, "Snapdragon 8 Gen 3", "adreno7", "Adreno (TM) 750", "medium"),
    ("I2302", "iQOO Neo 9 Pro", 1260, 2800, 420, 933, 3.0, (14,), {14: "UP1A.231005.007"}, 8, 12, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "medium"),
    # ================= HONOR =================
    ("BVL-AN16", "Honor Magic6 Pro", 1440, 3120, 412, 891, 3.5, (14, 15, 16), {14: "HONORBVL-AN16"}, 8, 16, "Snapdragon 8 Gen 3", "adreno7", "Adreno (TM) 750", "medium"),
    ("VER-N49", "Honor Magic V2", 1060, 2376, 353, 792, 3.0, (13, 14), {13: "HONORVER-N49"}, 8, 16, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "medium"),
    ("FNE-NX9", "Honor 70", 1080, 2400, 360, 800, 3.0, (12, 13), {12: "HONORFNE-NX9"}, 8, 8, "Snapdragon 778G", "adreno6", "Adreno (TM) 642L", "medium"),
    # ================= SONY XPERIA =================
    ("XQ-DQ72", "Xperia 1 V", 1644, 3840, 438, 1024, 3.75, (13, 14, 15), {13: "67.1.A.2.112"}, 8, 12, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "medium"),
    ("XQ-CT72", "Xperia 1 IV", 1644, 3840, 438, 1024, 3.75, (12, 13), {12: "64.1.A.0.891"}, 8, 12, "Snapdragon 8 Gen 1", "adreno7", "Adreno (TM) 730", "medium"),
    ("XQ-DE72", "Xperia 5 V", 1080, 2520, 360, 840, 3.0, (13, 14, 15), {13: "67.1.A.2.112"}, 8, 8, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "medium"),
    ("XQ-CQ72", "Xperia 5 IV", 1080, 2520, 360, 840, 3.0, (12, 13), {12: "64.1.A.0.969"}, 8, 8, "Snapdragon 8 Gen 1", "adreno7", "Adreno (TM) 730", "medium"),
    ("XQ-DC72", "Xperia 10 V", 1080, 2520, 360, 840, 3.0, (13,), {13: "68.0.A.0.829"}, 8, 6, "Snapdragon 695", "adreno6", "Adreno (TM) 619", "medium"),
    # ================= NOTHING =================
    ("A065", "Nothing Phone (2)", 1080, 2412, 360, 804, 3.0, (13, 14, 15), {13: "TP1A.230624.014"}, 8, 12, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "high"),
    ("A142", "Nothing Phone (2a)", 1080, 2412, 360, 804, 3.0, (14, 15), {14: "UP1A.231005.007"}, 8, 12, "Dimensity 7200 Pro", "mali_valhall", "G610 MC8", "medium"),
    ("A063", "Nothing Phone (1)", 1080, 2400, 360, 800, 3.0, (12, 13, 14), {12: "SKQ1.211019.001", 13: "TP1A.220624.014"}, 8, 8, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "high"),
    # ================= ASUS =================
    ("ASUS_AI2401", "ROG Phone 8 Pro", 1080, 2400, 360, 800, 3.0, (14, 15), {14: "UKQ1.230924.001"}, 8, 16, "Snapdragon 8 Gen 3", "adreno7", "Adreno (TM) 750", "high"),
    ("ASUS_AI2205", "ROG Phone 7", 1080, 2400, 360, 800, 3.0, (13, 14), {13: "TKQ1.221114.001"}, 8, 16, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    ("ASUS_AI2201", "ROG Phone 6", 1080, 2400, 360, 800, 3.0, (12, 13), {12: "SKQ1.211019.001", 13: "TKQ1.221114.001"}, 8, 12, "Snapdragon 8+ Gen 1", "adreno7", "Adreno (TM) 730", "high"),
    ("ASUS_AI2302", "Zenfone 10", 1080, 2400, 360, 800, 3.0, (13, 14, 15), {13: "TP1A.220905.001", 14: "UKQ1.230924.001"}, 8, 8, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    # ================= NUBIA / REDMAGIC =================
    ("NX769J", "RedMagic 9 Pro", 1116, 2480, 372, 827, 3.0, (14, 15), {14: "UKQ1.230917.001"}, 8, 16, "Snapdragon 8 Gen 3", "adreno7", "Adreno (TM) 750", "high"),
    ("NX729J", "RedMagic 8 Pro", 1116, 2480, 372, 827, 3.0, (13, 14), {13: "TKQ1.221114.001"}, 8, 12, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
    ("NX712J", "Nubia Z50 Ultra", 1116, 2480, 372, 827, 3.0, (13, 14), {13: "TKQ1.221114.001"}, 8, 12, "Snapdragon 8 Gen 2", "adreno7", "Adreno (TM) 740", "high"),
]

#: Delta de barra de sistema por OEM (patron de las capturas reales del SDK:
#: Samsung 81 px, resto 0 con gesture nav).
_AVAIL_DELTA_BY_BRAND = {
    "Samsung": 81,
}


def _expand(row: Tuple, brand: str) -> Dict[str, Any]:
    (model, name, pw, ph, cw, ch, dpr, osmajors, builds,
     cores, memory, soc, gpu_family, gpu_model, conf) = row
    return {
        "brand": brand,
        "model": model,
        "name": name,
        "panel": (pw, ph),
        "width": cw,
        "height": ch,
        "dpr": dpr,
        "osmajors": tuple(osmajors),
        "builds": dict(builds or {}),
        "cores": cores,
        "memory": memory,          # RAM fisica (GB); deviceMemory se cappea a 8
        "soc": soc,
        "gpu_family": gpu_family,
        "gpu_model": gpu_model,
        "avail_delta": _AVAIL_DELTA_BY_BRAND.get(brand, 0),
        "conf": conf,
    }


#: (marca, cantidad de entradas) en orden de aparicion en _RAW_DEVICES.
#: El runtime valida que los rangos cubren EXACTAMENTE la lista, y un
#: tripwire de prefijos univocos revienta en import si algo se desalinea.
_BRANDS: Tuple[Tuple[str, int], ...] = (
    ("Samsung", 38), ("Google", 12), ("Xiaomi", 21), ("OnePlus", 9),
    ("Motorola", 8), ("Realme", 6), ("OPPO", 5), ("Vivo", 4), ("Honor", 3),
    ("Sony", 5), ("Nothing", 3), ("ASUS", 4), ("Nubia", 3),
)

#: Prefijos de modelo que SOLO una marca usa (sanity, no validacion completa).
_BRAND_TRIPWIRES = {
    "Samsung": ("SM-",),
    "Google": ("Pixel",),
    "Sony": ("XQ-",),
    "ASUS": ("ASUS_",),
    "Nubia": ("NX",),
    "Nothing": ("A06", "A14"),
}


def _build_db() -> List[Dict[str, Any]]:
    db: List[Dict[str, Any]] = []
    pos = 0
    total = len(_RAW_DEVICES)
    for brand, count in _BRANDS:
        for row in _RAW_DEVICES[pos:pos + count]:
            db.append(_expand(row, brand))
        pos += count
    if pos != total:
        raise RuntimeError(
            "brand ranges cover {0} entries but the DB has {1}: fix _BRANDS"
            .format(pos, total))
    for d in db:
        prefixes = _BRAND_TRIPWIRES.get(d["brand"])
        if prefixes and not d["model"].startswith(prefixes):
            raise RuntimeError(
                "brand/model mismatch: {0!r} tagged as {1!r}".format(
                    d["model"], d["brand"]))
    return db


ANDROID_DEVICES: List[Dict[str, Any]] = _build_db()

# ---------------------------------------------------------------------------
# Legacy FalseViews compatibility (sin cambios semánticos, FB versions webview)
# ---------------------------------------------------------------------------

FB_APP_VERSIONS = [
    "427.0.0.31.63", "435.0.0.42.112", "440.0.0.32.112",
    "445.0.0.34.118", "450.0.0.38.109", "452.0.0.41.111",
]

COUNTRY_REGIONAL_DATA: Dict[str, Dict[str, Any]] = {
    "MX": {
        "timezones": ["America/Mexico_City", "America/Monterrey", "America/Cancun",
                      "America/Tijuana", "America/Hermosillo", "America/Matamoros",
                      "America/Chihuahua", "America/Mazatlan"],
        "primary_lang": "es-MX",
        "accept_language": "es-MX,es;q=0.9,en-US;q=0.8,en;q=0.7",
        "languages": ["es-MX", "es", "en-US", "en"],
    },
    "ES": {
        "timezones": ["Europe/Madrid", "Atlantic/Canary", "Africa/Ceuta"],
        "primary_lang": "es-ES",
        "accept_language": "es-ES,es;q=0.9,en;q=0.8",
        "languages": ["es-ES", "es", "en"],
    },
    "CO": {
        "timezones": ["America/Bogota"],
        "primary_lang": "es-CO",
        "accept_language": "es-CO,es;q=0.9,en;q=0.8",
        "languages": ["es-CO", "es", "en"],
    },
    "AR": {
        "timezones": ["America/Argentina/Buenos_Aires", "America/Argentina/Cordoba",
                      "America/Argentina/Mendoza", "America/Argentina/Salta",
                      "America/Argentina/Ushuaia"],
        "primary_lang": "es-AR",
        "accept_language": "es-AR,es;q=0.9,en;q=0.8",
        "languages": ["es-AR", "es", "en"],
    },
    "PE": {"timezones": ["America/Lima"], "primary_lang": "es-PE",
           "accept_language": "es-PE,es;q=0.9,en;q=0.8",
           "languages": ["es-PE", "es", "en"]},
    "EC": {"timezones": ["America/Guayaquil", "Pacific/Galapagos"],
           "primary_lang": "es-EC", "accept_language": "es-EC,es;q=0.9,en;q=0.8",
           "languages": ["es-EC", "es", "en"]},
    "US": {
        "timezones": ["America/New_York", "America/Chicago", "America/Denver",
                      "America/Los_Angeles", "America/Phoenix", "America/Anchorage",
                      "Pacific/Honolulu"],
        "primary_lang": "en-US",
        "accept_language": "en-US,en;q=0.9,es;q=0.8",
        "languages": ["en-US", "en", "es"],
    },
    "GT": {"timezones": ["America/Guatemala"], "primary_lang": "es-GT",
           "accept_language": "es-GT,es;q=0.9,en;q=0.8", "languages": ["es-GT", "es", "en"]},
    "DO": {"timezones": ["America/Santo_Domingo"], "primary_lang": "es-DO",
           "accept_language": "es-DO,es;q=0.9,en;q=0.8", "languages": ["es-DO", "es", "en"]},
    "BR": {
        "timezones": ["America/Sao_Paulo", "America/Fortaleza", "America/Recife",
                      "America/Manaus", "America/Belem", "America/Cuiaba"],
        "primary_lang": "pt-BR",
        "accept_language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
        "languages": ["pt-BR", "pt", "en-US", "en"],
    },
    "UY": {"timezones": ["America/Montevideo"], "primary_lang": "es-UY",
           "accept_language": "es-UY,es;q=0.9,en;q=0.8", "languages": ["es-UY", "es", "en"]},
    "CA": {
        "timezones": ["America/Toronto", "America/Vancouver", "America/Edmonton",
                      "America/Winnipeg", "America/Halifax", "America/St_Johns"],
        "primary_lang": "en-CA",
        "accept_language": "en-CA,en;q=0.9,fr-CA;q=0.8,fr;q=0.7",
        "languages": ["en-CA", "en", "fr-CA", "fr"],
    },
}

# UAs canonicos. El placeholder {major} es el contrato del SDK:
# device_to_persona_parts hace ua.replace("{major}", chrome_major).
UA_BROWSER_TEMPLATE = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/{major}.0.0.0 Mobile Safari/537.36"
)
UA_WEBVIEW_TEMPLATE = (
    "Mozilla/5.0 (Linux; Android {osmajor}; {model} Build/{build}; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/{wvfull} "
    "Mobile Safari/537.36"
)


class FakeDevice:
    """One coherent Android identity, ready for AntiBrow.

    API legacy compatible con FalseViews: ``GenerateDevice(country, referrer)``
    popula ``user_agent`` / ``client_hint_brands`` con el mismo contrato que la
    clase original. La diferencia: en modo browser el UA es el REDUCIDO real
    (``Android 10; K``) y el modelo viaja en client hints, que es lo que hace
    Chrome desde la UA reduction - la version original ponia modelo y build en
    el UA de browser, un anacronismo detectable.
    """

    def __init__(self, country: Optional[str] = None, referrer: str = "",
                 rng: Optional[random.Random] = None,
                 min_conf: str = "medium") -> None:
        self._rng = rng or random
        pool = [d for d in ANDROID_DEVICES if _conf_rank(d["conf"]) >= _conf_rank(min_conf)]
        if not pool:
            raise ValueError("empty device pool for min_conf=%r" % min_conf)
        self.device = self._rng.choice(pool)
        self.model = self.device["model"]
        # El major se elige primero; el build tiene que ser del major
        # declarado o no hay build (browser-only). Elegir build de otro
        # major seria la incoherencia SP1A-con-Android-13 de la DB original.
        self.android_ver = self._rng.choice(list(self.device["osmajors"]))
        self.build = self.device["builds"].get(self.android_ver)
        self.width = self.device["width"]
        self.height = self.device["height"]
        self.dpr = self.device["dpr"]
        self.cores = self.device["cores"]
        self.memory = self.device["memory"]
        self.soc = self.device["soc"]
        self.chrome_major: Optional[int] = None   # lo fija el KERNEL, no la DB
        self.chrome_full: Optional[str] = None   # solo usado en modo webview
        self.user_agent: Optional[str] = None
        self.client_hint_brands: Optional[List[Dict[str, str]]] = None
        self.ua_mode: str = "browser"
        self.fbav: Optional[str] = None
        self.country = country
        self.referrer = referrer
        if referrer or country:
            self.GenerateDevice(country or "US", referrer)

    # ------------------------------------------------------------------
    def GenerateDevice(self, country: str, referrer: str,
                       chrome_major: int = 158) -> None:
        """Legacy entrypoint. chrome_major viene del kernel antibrow."""
        self.country = country
        self.referrer = referrer
        self.chrome_major = chrome_major
        is_facebook_app = referrer == "https://lm.facebook.com/"
        if is_facebook_app and self.build is None:
            # WebView necesita build real del (modelo, major); sin build
            # conocido caemos a browser en vez de inventar uno.
            is_facebook_app = False
        self.ua_mode = "webview" if is_facebook_app else "browser"
        if is_facebook_app:
            fbav = self._rng.choice(FB_APP_VERSIONS)
            self.fbav = fbav
            # WebView reporta version completa; el major sigue al kernel.
            tail = self._rng.randint(1000, 9999)
            patch = self._rng.randint(10, 99)
            self.chrome_full = "{0}.0.{1}.{2}".format(chrome_major, tail, patch)
            self.user_agent = UA_WEBVIEW_TEMPLATE.format(
                osmajor=self.android_ver, model=self.model,
                build=self.build, wvfull=self.chrome_full) \
                + " [FB_IAB/FB4A;FBAV/{0};]".format(fbav)
            self.client_hint_brands = [
                {"brand": "Chromium", "version": str(chrome_major)},
                {"brand": "Android WebView", "version": str(chrome_major)},
                {"brand": "Not?A_Brand", "version": "24"},
            ]
        else:
            self.fbav = None
            self.chrome_full = "{0}.0.0.0".format(chrome_major)
            self.user_agent = UA_BROWSER_TEMPLATE.format(major=chrome_major)
            self.client_hint_brands = [
                {"brand": "Chromium", "version": str(chrome_major)},
                {"brand": "Google Chrome", "version": str(chrome_major)},
                {"brand": "Not?A_Brand", "version": "24"},
            ]

    # ------------------------------------------------------------------
    def device_class(self) -> Tuple:
        """Lo que un scanner lee como 'dispositivo distinto'."""
        return (
            self.model, self.android_ver, self.width, self.height, self.dpr,
            min(self.memory, 8), self.cores, self.device["gpu_model"],
            self.device["gpu_family"], self.ua_mode, self.build,
        )

    def fingerprint(self) -> Dict[str, Any]:
        """Resumen legible de la identidad elegida."""
        d = self.device
        return {
            "brand": d["brand"], "model": d["model"], "name": d["name"],
            "soc": d["soc"], "gpu": d["gpu_model"], "gpuFamily": d["gpu_family"],
            "panel": d["panel"], "css": [self.width, self.height],
            "dpr": self.dpr, "android": self.android_ver,
            "build": self.build, "cores": self.cores,
            "deviceMemory": min(self.memory, 8),
            "uaMode": self.ua_mode, "ua": self.user_agent,
            "conf": d["conf"],
        }

    # ------------------------------------------------------------------
    def to_device_row(self) -> Dict[str, Any]:
        """Fila en el formato EXACTO que espera generate_persona(device=...).

        Estructura calcar de ``antibrow.android_devices.ANDROID_FALLBACK_DEVICES``
        (la usan device_to_persona_parts y el canal de capturas reales).

        El UA sale con el placeholder ``{major}`` — el contrato del corpus
        oficial: ``device_to_persona_parts`` lo reemplaza con el chrome_major
        del KERNEL al crear la persona, y ``with_kernel_version`` sabe
        reescribirlo si el perfil migra de kernel. La fila es independiente
        de la version de Chrome; el major lo manda el binario, no la DB.
        """
        d = self.device
        webgl, webgpu = GPU_FAMILIES[d["gpu_family"]](d["gpu_model"])
        build = self.build
        if self.ua_mode == "webview" and not build:
            raise ValueError(
                "webview mode needs a real build for {0} on Android {1}; "
                "regenerate in browser mode".format(self.model, self.android_ver))
        if self.ua_mode == "webview":
            # El major del WebView sigue al kernel: placeholder en su lugar.
            tail = self._rng.randint(1000, 9999)
            patch = self._rng.randint(10, 99)
            wvfull = "{{major}}.0.{0}.{1}".format(tail, patch)
            ua = UA_WEBVIEW_TEMPLATE.format(
                osmajor=self.android_ver, model=self.model,
                build=build, wvfull=wvfull)
            if self.fbav:
                # El tag FB viaja en el persona.ua: toda request del
                # webview real lo lleva, no solo la primera pagina.
                ua += " [FB_IAB/FB4A;FBAV/{0};]".format(self.fbav)
        else:
            ua = UA_BROWSER_TEMPLATE  # ya contiene el literal {major}
        avail_h = self.height - d["avail_delta"]
        return {
            "model": self.model,
            "os": "android",
            # UA reduction: osMajor del row SIEMPRE 10 (frozen); la version
            # real viaja en uaData.platformVersion.
            "osMajor": 10,
            "ua": ua,
            "navigator": {
                "deviceMemory": min(self.memory, 8),
                "hardwareConcurrency": self.cores,
                "maxTouchPoints": 5,
                "platform": "Linux armv81",
                "vendor": "Google Inc.",
                "uaData": {
                    "architecture": "",
                    "bitness": "",
                    "formFactors": ["Mobile"],
                    "mobile": True,
                    "model": self.model,
                    "platform": "Android",
                    "platformVersion": "{0}.0.0".format(self.android_ver),
                },
            },
            "screen": {
                "availWidth": self.width,
                "availHeight": avail_h,
                "colorDepth": 24,
                "devicePixelRatio": self.dpr,
                "height": self.height,
                "isExtended": False,
                "orientation": {"angle": 0, "type": "portrait-primary"},
                "width": self.width,
            },
            "webgl": webgl,
            "webgpu": webgpu,
            "audio": {"maxChannelCount": 1, "sampleRate": 44100},
            "connection": {
                "downlink": self._rng.choice([1.55, 2.5, 5, 10]),
                "downlinkMax": None,
                "effectiveType": "4g",
                "rtt": self._rng.choice([50, 100, 150, 200]),
                "saveData": False,
                "type": "wifi",
            },
            "fonts": list(CAPTURED_FONTS),
        }


_CONF_ORDER = {"high": 2, "medium": 1, "low": 0}


def _conf_rank(conf: str) -> int:
    return _CONF_ORDER.get(conf, 0)


def device_count(min_conf: str = "low") -> int:
    return sum(1 for d in ANDROID_DEVICES if _conf_rank(d["conf"]) >= _conf_rank(min_conf))


def space_summary() -> Dict[str, int]:
    """Tamano honesto del espacio emulable por nivel.

    - ``model_x_os_classes``: (modelo, Android major) distintos que un
      scanner lee como dispositivos distintos (modelo en Sec-CH-UA-Model +
      platformVersion + pantalla + GPU + deviceMemory del conjunto).
    - ``webview_identities``: (modelo, major) con build REAL conocido —
      las unicas combinaciones legitimas para modo WebView.
    - Las identidades completas (seeds canvas/audio/domrect + tuple) son
      ilimitadas: cada persona nueva tira seeds nuevos.
    """
    devices = len(ANDROID_DEVICES)
    model_os = sum(len(d["osmajors"]) for d in ANDROID_DEVICES)
    webview_combos = sum(
        1 for d in ANDROID_DEVICES for major in d["osmajors"]
        if major in d["builds"])
    high = sum(1 for d in ANDROID_DEVICES if d["conf"] == "high")
    return {
        "devices": devices,
        "verified_high_conf": high,
        "model_x_os_classes": model_os,
        "webview_identities_with_real_build": webview_combos,
    }


if __name__ == "__main__":
    import json as _json
    rng = random.Random(1)
    dev = FakeDevice(rng=rng)
    dev.GenerateDevice("MX", "", chrome_major=158)
    print(_json.dumps(dev.fingerprint(), indent=2))
    print("--- device row (SDK) ---")
    print(_json.dumps(dev.to_device_row(), indent=2)[:1200])
    print("--- space ---")
    print(_json.dumps(space_summary(), indent=2))
