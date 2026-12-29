"""Take the layer functions of patch 85 out of a prepared driver, so that both of its tests run the driver's own text."""
from pathlib import Path

VARIANTS = {  # Other ways to ask, for comparison. The driver does not have them.
    "driver": (),
    "mapped": (("steady ? CAToneMapModeNever : CAToneMapModeAutomatic", "steady ? CAToneMapModeIfSupported : CAToneMapModeAutomatic"),
               ("steady ? 1.2 : 0", "steady ? 4 : 0")),
    "automatic": (("steady ? CAToneMapModeNever : CAToneMapModeAutomatic", "CAToneMapModeAutomatic"),),
    "high": (("CADynamicRangeConstrainedHigh", "CADynamicRangeHigh"),),
    "missing": (("    keep_headroom(layer, colorspace);\n", ""),),
    "always": (("steady = colorspace == WMTColorSpaceSRGB &&", "steady = colorspace != 99 &&"),),
    "wide": (("steady = colorspace == WMTColorSpaceSRGB &&", "steady = (colorspace == WMTColorSpaceSRGB || colorspace == WMTColorSpaceBT2020) &&"),),
    "float": (("format == MTLPixelFormatRGB10A2Unorm)", "format == MTLPixelFormatRGB10A2Unorm || format == MTLPixelFormatRGBA16Float)"),),
}


def functions(source, variant="driver"):
    text = (Path(source) / "winemetal/unix/winemetal_unix.c").read_text()

    def cut(start, end):
        if text.count(start) != 1:
            raise ValueError(f"Expected one {start!r}")
        at = text.index(start)
        return text[at:text.index(end, at)]
    out = (cut("void\nexecute_on_main(", "static NTSTATUS") + cut("CFStringRef\nGetColorSpaceName", "static NTSTATUS")
           + cut("// macOS keeps room above white", "static NTSTATUS\n_WMTGetPrimaryDisplayId")
           + cut("static NTSTATUS\n_MetalLayer_getEDRValue", "static NTSTATUS\n_MTLLibrary"))
    # Whatever the driver learns about HDR from a layer must come from the flag that the option leaves off.
    # The description of a display also holds the headroom, but nobody may use it: outside of the header and this file,
    # only the presenter reads the field, and it takes it from the layer.
    name, field = "maximumExtendedDynamicRangeColorComponentValue", "maximum_edr_color_component_value"
    files = {str(p.relative_to(source)): p.read_text(errors="replace") for p in Path(source).rglob("*") if p.suffix in (".c", ".cpp", ".h", ".hpp", ".m", ".mm")}
    presenter = files["dxmt/dxmt_presenter.cpp"]
    if (sum(s.count(name) for s in files.values()) != 3 or text.count(f"layer.wantsExtendedDynamicRangeContent ? screen.{name} : 1.0") != 2
            or cut("_WMTGetDisplayDescription(", "static NTSTATUS").count(f"desc_out->{field} = [screen {name}]") != 1
            or {n for n, s in files.items() if field in s} != {"winemetal/winemetal.h", "winemetal/unix/winemetal_unix.c", "dxmt/dxmt_presenter.cpp"}
            or presenter.count(field) != presenter.count(f"display_edr_value_.{field}")):
        raise ValueError("The driver reads the headroom in another way than this test knows.")
    for old, new in VARIANTS[variant]:
        if out.count(old) != 1:
            raise ValueError(f"Variant {variant} does not fit")
        out = out.replace(old, new)
    return out


def compile_line(source, folder, program, variant="driver", arch="x86_64"):
    (folder / "driver85.inc").write_text(functions(source, variant))
    return ["/usr/bin/clang", "-arch", arch, "-x", "objective-c", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter", "-Wno-unused-function", "-mmacosx-version-min=26.0",
            "-I", folder, "-I", Path(source).resolve(strict=True) / "winemetal", Path(__file__).with_name(program),
            *(x for f in ("AppKit", "Metal", "QuartzCore", "IOKit") for x in ("-framework", f)), "-o", folder / "program"]
