"""Take the layer functions of patch 85 out of a prepared driver, so that both of its tests run the driver's own text."""
from pathlib import Path

VARIANTS = {  # Other ways to ask, for comparison. The driver does not have them.
    "driver": (),
    "mapped": (("steady ? CAToneMapModeNever : CAToneMapModeAutomatic", "steady ? CAToneMapModeIfSupported : CAToneMapModeAutomatic"),
               ("steady ? 1.2 : 0", "steady ? 4 : 0")),
    "automatic": (("steady ? CAToneMapModeNever : CAToneMapModeAutomatic", "CAToneMapModeAutomatic"),),
    "high": (("CADynamicRangeConstrainedHigh", "CADynamicRangeHigh"),),
    "missing": (("    keep_headroom(layer, colorspace);\n", ""),),
    "always": (("(colorspace == WMTColorSpaceSRGB || colorspace == WMTColorSpaceBT2020) &&", "colorspace != 99 &&"),),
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
    reads = text.count("screen.maximumExtendedDynamicRangeColorComponentValue")
    if reads != 2 or text.count("layer.wantsExtendedDynamicRangeContent ? screen.maximumExtendedDynamicRangeColorComponentValue : 1.0") != reads:
        raise ValueError("The driver reads the headroom of a layer in another way than this test knows.")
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
