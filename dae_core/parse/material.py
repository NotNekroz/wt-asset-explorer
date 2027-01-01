"""Material definitions, MTL template library, and backward-compatible facade for texture/glass/bake helpers."""

import os
from os import getcwd, makedirs, mkdir, path
from pathlib import Path
from struct import pack
import sys
import time as _time

from PIL import Image
from PIL.ImageChops import invert

sys.path.append(path.dirname(path.dirname(path.abspath(__file__))))

import util.log as log
from util.assetcacher import AssetCacher
from util.enums import *
from util.fileread import *
from util.terminable import SafeEnumerate, SafeIter, SafeRange, Terminable

try:
    from parse.dds_io import (
        DDSX_HEADER_SIZE,
        DDSx,
        DDSxTexturePack2,
        _findTexconv,
        _loadDdsArray,
        _loadDdsImage,
        _texconv_convert_dds_bytes,
        linearF32ToSrgbU8,
        readDdsRgba,
        readRgbaImage,
        srgbDecodeU8ToLinearF32,
        srgbEncodeU8,
        srgbToLinear,
    )
    from parse.glass_look import (
        OBJ_GLASS_ALPHA_MIN,
        OBJ_GLASS_ALPHA_SCALE,
        OBJ_GLASS_CLEAR_ALPHA,
        OBJ_GLASS_CLEAR_MIN,
        OBJ_GLASS_NS,
        OBJ_GLASS_TINT,
        _cleanTexStem,
        _readTexRgba,
        computeGlassLook,
        inspectDiffuseAlpha,
        makeOpaqueDiffuseForObj,
        sampleCoatingLut,
    )
    from parse.tex_bake import (
        CAMO_CLASS_EXCLUDED,
        CAMO_CLASS_KEYS,
        CONVERTED_SUBDIR,
        DIAG_LINES,
        FIXED_SKIN_OVERLAYS,
        GLOSS_METAL_SCALE,
        GLOSS_SMOOTH_SCALE,
        NET_ALPHA_CUTOFF,
        NET_CAMO_BAKE,
        NET_CLASS_KEY,
        NET_MASK_RES,
        NET_NODES,
        NET_PAINTED_MASKS,
        NORMAL_FLIP_G,
        OBJ_BUMP_STRENGTH,
        OBJ_NORMAL_GLTF_PNG,
        OBJ_SRGB_PREENCODE,
        OPAQUE_BAKE_FOR_MASK_ALPHA,
        SKIN_GLTF,
        SKIN_OVERRIDES,
        SKIN_USED,
        VEHICLE_SWAPS_USED,
        VEHICLE_TEX_SWAPS,
        _ALPHA_DIFFUSES,
        _NET_DIFFUSES,
        _bakeNetColour,
        _isNonCamoTexture,
        _loadSkinRgba,
        _normalRgbFromArr,
        _skinWritten,
        alphaTestCutoff,
        bakeCamoPairs,
        bakedDiffuseName,
        blendNormalWithDetail,
        buildNetPaintedMasks,
        buildObjNormalMaps,
        clearCamoBakeState,
        clearSkinOverrides,
        clearVehicleTexSwaps,
        convertedRelPath,
        convertedTexDir,
        decodeGlossMetalForObj,
        decodeNormalForGltf,
        decodeNormalForObj,
        decodeNormalForObjSrgb,
        diag,
        getCamoPair,
        getMaterialAoTex,
        getMaterialDetailMaps,
        glossMetalMaps,
        hasGlossMetal,
        isCamoClass,
        objMetalSuffix,
        objNormalFile,
        objRoughSuffix,
        registerSkinOverrideResetHook,
        setFixedSkinOverlays,
        setNetNodes,
        setNetPaintedMasks,
        setSkinOverrides,
        setVehicleTexSwaps,
        skinOverride,
        swapVehicleTex,
    )
except ImportError:
    from dds_io import (
        DDSX_HEADER_SIZE,
        DDSx,
        DDSxTexturePack2,
        _findTexconv,
        _loadDdsArray,
        _loadDdsImage,
        _texconv_convert_dds_bytes,
        linearF32ToSrgbU8,
        readDdsRgba,
        readRgbaImage,
        srgbDecodeU8ToLinearF32,
        srgbEncodeU8,
        srgbToLinear,
    )
    from glass_look import (
        OBJ_GLASS_ALPHA_MIN,
        OBJ_GLASS_ALPHA_SCALE,
        OBJ_GLASS_CLEAR_ALPHA,
        OBJ_GLASS_CLEAR_MIN,
        OBJ_GLASS_NS,
        OBJ_GLASS_TINT,
        _cleanTexStem,
        _readTexRgba,
        computeGlassLook,
        inspectDiffuseAlpha,
        makeOpaqueDiffuseForObj,
        sampleCoatingLut,
    )
    from tex_bake import (
        CAMO_CLASS_EXCLUDED,
        CAMO_CLASS_KEYS,
        CONVERTED_SUBDIR,
        DIAG_LINES,
        FIXED_SKIN_OVERLAYS,
        GLOSS_METAL_SCALE,
        GLOSS_SMOOTH_SCALE,
        NET_ALPHA_CUTOFF,
        NET_CAMO_BAKE,
        NET_CLASS_KEY,
        NET_MASK_RES,
        NET_NODES,
        NET_PAINTED_MASKS,
        NORMAL_FLIP_G,
        OBJ_BUMP_STRENGTH,
        OBJ_NORMAL_GLTF_PNG,
        OBJ_SRGB_PREENCODE,
        OPAQUE_BAKE_FOR_MASK_ALPHA,
        SKIN_GLTF,
        SKIN_OVERRIDES,
        SKIN_USED,
        VEHICLE_SWAPS_USED,
        VEHICLE_TEX_SWAPS,
        _ALPHA_DIFFUSES,
        _NET_DIFFUSES,
        _bakeNetColour,
        _isNonCamoTexture,
        _loadSkinRgba,
        _normalRgbFromArr,
        _skinWritten,
        alphaTestCutoff,
        bakeCamoPairs,
        bakedDiffuseName,
        blendNormalWithDetail,
        buildNetPaintedMasks,
        buildObjNormalMaps,
        clearCamoBakeState,
        clearSkinOverrides,
        clearVehicleTexSwaps,
        convertedRelPath,
        convertedTexDir,
        decodeGlossMetalForObj,
        decodeNormalForGltf,
        decodeNormalForObj,
        decodeNormalForObjSrgb,
        diag,
        getCamoPair,
        getMaterialAoTex,
        getMaterialDetailMaps,
        glossMetalMaps,
        hasGlossMetal,
        isCamoClass,
        objMetalSuffix,
        objNormalFile,
        objRoughSuffix,
        registerSkinOverrideResetHook,
        setFixedSkinOverlays,
        setNetNodes,
        setNetPaintedMasks,
        setSkinOverrides,
        setVehicleTexSwaps,
        skinOverride,
        swapVehicleTex,
    )


def ftm(tex: str):
    """Format texture name to material name fragment."""
    tex = tex.split("*")[0]
    splitted = tex.split("_")

    noTex = True
    for i in range(len(splitted) - 1, 0, -1):
        part = splitted[i]
        if part == "tex":
            if i + 1 < len(splitted) and len(splitted[i + 1]) <= 2:
                splitted.pop(i + 1)
            splitted.pop(i)
            noTex = False
            break

    if noTex and len(splitted[-1]) < 2:
        splitted.pop()

    return "_".join(splitted)


def addComp(list: list[str], comp: str):
    if comp is not None:
        list.append(ftm(comp))


def getBestTex(self: Terminable, ddsx: list[DDSx]):
    best = ddsx[0]
    for i in SafeRange(self, 1, len(ddsx)):
        cur = ddsx[i]
        if cur.getPixelCnt() > best.getPixelCnt():
            best = cur
    return best


class TexturePathDict:
    class Texture:
        def __repr__(self):
            return f"<{self.tex}:{self.texType}>"

        def __init__(self, tex: str, texType: int, texPath: str):
            self.__tex = tex
            self.__texType = texType
            self.__texPath = texPath
            self.__newName: str = self.tex + "m" if texType == TEXTURE_MASKED else None

        def setType(self, texType: int):
            self.__texType = texType

        @property
        def newName(self):
            return self.__newName

        @property
        def tex(self):
            return self.__tex

        @property
        def texType(self):
            return self.__texType

        @property
        def texPath(self):
            return self.__texPath

    def __init__(self, customPath: str = None):
        self.__d: dict[str, TexturePathDict.Texture] = {}
        self.__customPath = "models" if customPath is None else f"models/{customPath}"

    def getTexPath(self, texName: str):
        cachedDDSx = AssetCacher.getCachedAsset(DDSx, texName)
        if cachedDDSx:
            return f"{self.customPath}/{cachedDDSx[0].getParentName()}"
        return self.customPath

    def get(self, texName: str):
        return self.__d.get(texName)

    def append(self, texName: str, texType: int, vmt: list[str], vmtKey: str):
        texName = MaterialData.getTexFileName(texName)
        texPath = self.getTexPath(texName)
        tex = TexturePathDict.Texture(texName, texType, texPath)

        if tex.newName:
            texName = tex.newName

        vmt.append(f'${vmtKey} "{texPath}/{texName}"')
        self.__d[texName] = tex
        return tex

    def getDict(self):
        return self.__d

    @property
    def customPath(self):
        return self.__customPath


class MaterialData(Terminable):
    def __repr__(self):
        return f"<MaterialData {self.getName()}>"

    def __init__(self):
        self.__name: str = None
        self.__params: dict[str, str] = None

        self.diff = (0, 0, 0, 1)
        self.amb = (0, 0, 0, 1)
        self.emis = (0, 0, 0, 1)
        self.spec = (0, 0, 0, 1)

        self.cls: str = None
        self.par: str = None

        self.__detailList: list[str] = None
        self.__detailNormalList: list[str] = None
        self.__textureSlots: list[str] = [None for _ in range(11)]
        self._rawTextures: list[str] = []

    @property
    def textures(self) -> list[str]:
        """Material's textures as the game loads them on the current vehicle (see swapVehicleTex)."""
        out = [swapVehicleTex(t) for t in self._rawTextures]
        if FIXED_SKIN_OVERLAYS:
            for t in list(out):
                extra = FIXED_SKIN_OVERLAYS.get(str(t).split("*")[0].lower()) if isinstance(t, str) else None
                if extra and extra not in out:
                    out.append(extra)
        return out

    def isLayered(self):
        return self.cls.find("layered") != -1

    def isDynamic(self):
        return self.cls.find("dynamic") != -1

    def __generateName__(self):
        if len(self._rawTextures) == 0:
            return self.cls

        components: list[str] = []
        if not self.isLayered():
            addComp(components, self.__textureSlots[0])
            addComp(components, self.__textureSlots[1])

        detailStart = 3 if (not self.isDynamic() or self.isLayered()) else 4
        for i in range(detailStart, len(self.__textureSlots), 2):
            detail = self.__textureSlots[i]
            addComp(components, detail)
            if detail is None and i + 1 < len(self.__textureSlots):
                addComp(components, self.__textureSlots[i + 1])

        return "_".join(components) or self.cls or "material"

    def checkModifiedName(self, tex: str, texturePaths: TexturePathDict):
        if texturePaths is None or texturePaths.get(tex + "m") is None:
            return tex
        return tex + "m"

    @classmethod
    def getTexFileName(cls, tex: str):
        return tex.split("*")[0]

    def addTexSlot(self, slotName: str, tex: str):
        slotIdx = int(slotName[1:])
        self.__textureSlots[slotIdx] = tex
        self._rawTextures.append(tex)

    def getName(self):
        if self.__name is None:
            self.__name = self.__generateName__()
        return self.__name

    def setName(self, name: str):
        self.__name = name

    def getParams(self):
        if self.__params is None:
            params = {}
            for param in SafeIter(self, self.par.split("\n")):
                splitParam = param.split("=")
                if len(splitParam) == 1:
                    key, val = splitParam[0], ""
                else:
                    key, val = splitParam
                params[key] = val
            self.__params = params
        return self.__params

    def getTextureSlots(self):
        return [swapVehicleTex(t) for t in self.__textureSlots]

    def convertTex(
        self,
        texture: str,
        data: bytes,
        texturePaths: TexturePathDict = None,
        forceConvert: bool = False,
        texN: str = None,
    ):
        newName = None
        lookupKey = texture if texN is None else texN
        if texturePaths is not None and texturePaths.get(lookupKey) is not None:
            tex = texturePaths.get(lookupKey)
            texType = tex.texType
            if tex.newName is not None:
                newName = tex.newName
        else:
            texType = None

        if texType is None and len(data) >= 128 and data[:4] == b"DDS " and data[84:88] in (b"DXT1", b"DXT5"):
            return data, newName

        if texType is not None or forceConvert:
            try:
                img = Image.open(BytesIO(data))
                if texType is not None and texType != TEXTURE_GENERIC:
                    rgba = img.convert("RGBA")
                    img.close()
                    r, g, b, a = rgba.split()
                    img_size = rgba.size
                    rgba.close()
                    if texType == TEXTURE_MASKED:
                        img = Image.merge("RGBA", (r, g, b, invert(a)))
                    elif texType == TEXTURE_NORMAL:
                        whiteChannel = Image.new("L", img_size, 255)
                        img = Image.merge("RGBA", (a, g, whiteChannel, r))
                    else:
                        img = Image.merge("RGBA", (r, g, b, a))

                outBin = BytesIO()
                img.save(outBin, format="DDS")
                data = outBin.getvalue()
                outBin.close()
                img.close()
                return data, newName
            except Exception as e:
                print(f"[Pillow FAIL] {texture}: {e}")

        print(f"[texconv FALLBACK] {texture}")
        texconv_data = _texconv_convert_dds_bytes(data, "DDS")
        if texconv_data is not None:
            return texconv_data, newName

        print(f"[SKIP] Failed to convert texture: {texture}")
        return data, newName

    _exportedTextures = set()
    _exportLock = __import__("threading").Lock()

    @classmethod
    def clearExportedTexturesCache(cls):
        with cls._exportLock:
            cls._exportedTextures.clear()

    def skipsCamoTexture(self, tex) -> bool:
        """True for the camo texture of a material whose diffuse a custom skin already replaces."""
        if not SKIN_OVERRIDES or not self.diffuse or skinOverride(self.diffuse) is None:
            return False
        base = str(tex).split("*")[0].lower()
        norm_low = (_cleanTexStem(self.normal) or "").lower() or None
        if _isNonCamoTexture(base, norm_low):
            return False
        return "camo" in base and base != str(self.diffuse).split("*")[0].lower() and isCamoClass(self.cls)

    def _exportSkinTexture(self, name: str, src: str, outpath: str) -> bool:
        key = name.lower()
        if key in _skinWritten:
            return True

        import numpy as np

        arr = _loadSkinRgba(src)
        makedirs(outpath, exist_ok=True)

        if key.endswith("_n"):
            conv_dir = path.join(outpath, CONVERTED_SUBDIR)
            for stale in (
                f"{name}_obj.dds",
                f"{name}_gltf.png",
                f"{name}_mr.png",
                f"{name}_glass_mr.png",
                f"{name}_rough.png",
                f"{name}_metal.png",
                f"{name}_rough_s.png",
                f"{name}_metal_s.png",
                f"{name}_glass_rough.png",
                f"{name}_glass_metal.png",
                f"{name}_glass_rough_s.png",
                f"{name}_glass_metal_s.png",
                f"{name}_normal_s.png",
            ):
                for d_stale in (outpath, conv_dir):
                    try:
                        os.remove(path.join(d_stale, stale))
                    except OSError:
                        pass

            if arr[..., 3].min() == arr[..., 3].max():
                print(
                    f"[skin] WARNING {path.basename(src)}: the alpha channel is one flat value. "
                    "The preview reads the normal's X from alpha (the layout of the game's own normal maps), "
                    "so this file will show flat / wrong in the preview."
                )
        else:
            cls = str(getattr(self, "cls", "") or "").lower()
            is_opaque_camo = (
                isCamoClass(self.cls)
                and alphaTestCutoff(self) is None
                and "alpha_blend" not in cls
                and NET_CLASS_KEY not in cls
                and "glass" not in cls
            )
            if is_opaque_camo or arr[..., 3].max() == 0:
                arr[..., 3] = 255

        dst_file = path.join(outpath, f"{name}.dds")
        dst_abs_low = path.abspath(dst_file).lower()
        with MaterialData._exportLock:
            stale_keys = [k for k in MaterialData._exportedTextures if str(k[0]).lower() == dst_abs_low]
            MaterialData._exportedTextures.difference_update(stale_keys)

        Image.fromarray(np.ascontiguousarray(arr), "RGBA").save(dst_file, format="DDS")

        if key.endswith("_n") and SKIN_GLTF[0]:
            raw = path.join(outpath, f"{name}.dds")
            png = path.join(outpath, CONVERTED_SUBDIR, f"{name}_gltf.png")
            try:
                from parse.gltf_conv import make_gltf_normal

                make_gltf_normal(Path(raw))
            except Exception as e:
                print(f"[skin] WARNING {name}: GLB normal map failed: {type(e).__name__}: {e}")

            if not path.exists(png):
                print(
                    f"[skin] WARNING {name}: no {CONVERTED_SUBDIR}/{name}_gltf.png was produced from {path.basename(src)}; "
                    "the GLB will point at the raw .dds instead"
                )
                try:
                    Image.open(raw).load()
                except Exception as e:
                    print(f"[skin]   the written {name}.dds cannot be read back: {type(e).__name__}: {e}")

        _skinWritten.add(key)
        SKIN_USED.add(key)
        log.log(f"Skin texture {path.basename(src)} -> {name}.dds")
        return True

    def exportTexture(
        self,
        texture: str,
        output: str = getcwd(),
        forceConvert: bool = False,
        texturePaths: TexturePathDict = None,
        texN: str = None,
    ):
        outpath = path.join(output, "textures")
        clean_name = str(texture).split("*")[0]

        skinSrc = skinOverride(texture)
        if skinSrc is not None and texN in (None, clean_name):
            try:
                self._exportSkinTexture(clean_name, skinSrc, outpath)
                return
            except Exception as e:
                print(
                    f"[WARNING] Skin texture {path.basename(skinSrc)} not used "
                    f"({type(e).__name__}: {e}); extracting the game's {texture} instead"
                )

        doneKey = (
            path.abspath(path.join(outpath, clean_name + ".dds")),
            forceConvert,
            None if texN == clean_name else texN,
        )
        with MaterialData._exportLock:
            if doneKey in MaterialData._exportedTextures and path.exists(doneKey[0]):
                return
            MaterialData._exportedTextures.add(doneKey)

        makedirs(outpath, exist_ok=True)

        name = clean_name
        ddsx: list[DDSx] = AssetCacher.getCachedAsset(DDSx, name)
        if not ddsx:
            log.log(f"[WARNING] Texture {name} not found in cache. Attempting fallback search...")
            try:
                ddsx = AssetCacher.getCachedAsset(DDSx, name.lower())
            except Exception:
                pass
        if not ddsx:
            log.log(f"{name} not found anywhere in cache, skipping.")
            return

        data = getBestTex(self, ddsx).getDDS()
        data, texN = self.convertTex(texture, data, texturePaths, forceConvert, texN)
        if texN is not None:
            name = texN

        outFile = path.join(outpath, f"{name}.dds")
        with open(outFile, "wb") as file:
            file.write(data)
        log.log(f"Wrote {len(data)} bytes to {outFile}")

    def getDMF(self):
        buffer = BBytesIO()
        buffer.writeString(self.getName())
        buffer.writeString(self.cls)

        buffer.write(pack("ffff", *self.diff))
        buffer.write(pack("ffff", *self.amb))
        buffer.write(pack("ffff", *self.emis))
        buffer.write(pack("ffff", *self.spec))

        for tex in SafeIter(self, self.__textureSlots):
            buffer.writeString(tex)

        params = self.getParams()
        buffer.writeInt(len(params))
        for k in params:
            buffer.writeString(k)
            buffer.writeString(params[k])

        value = buffer.getvalue()
        buffer.close()
        return value

    def __eq__(self, other):
        return self.__textureSlots == other.__textureSlots

    def detail1IsDiffuse(self):
        return self.isLayered() and self.cls != "rendinst_simple_layered"

    @property
    def diffuse(self):
        if self.detail1IsDiffuse():
            self.__initDetailList__()
            return swapVehicleTex(self.__detailList[0]) if len(self.__detailList) >= 1 else None
        return swapVehicleTex(self.__textureSlots[0])

    @property
    def normal(self):
        if self.detail1IsDiffuse():
            self.__initDetailList__()
            if len(self.__detailNormalList) > 0:
                return swapVehicleTex(self.__detailNormalList[0])
        return swapVehicleTex(self.__textureSlots[2])

    @property
    def mask(self):
        return swapVehicleTex(self.__textureSlots[1])

    def __initDetailList__(self):
        if self.__detailList is None:
            detailList = []
            detailNormalList = []
            if self.cls != "dynamic_painted_by_mask":
                detailStart = 3 if (not self.isDynamic() or self.isLayered()) else 4
                for i in range(detailStart, len(self.__textureSlots), 2):
                    tex = self.__textureSlots[i]
                    if tex is not None:
                        detailList.append(tex)
                        detailNormalList.append(
                            self.__textureSlots[i + 1] if i + 1 < len(self.__textureSlots) else None
                        )
            self.__detailNormalList = detailNormalList
            self.__detailList = detailList

    @property
    def detail(self):
        self.__initDetailList__()
        return self.__detailList[1:] if self.detail1IsDiffuse() else self.__detailList

    @property
    def detailNormal(self):
        self.__initDetailList__()
        return self.__detailNormalList[1:] if self.detail1IsDiffuse() else self.__detailNormalList

    def getVMTcomments(self):
        return [
            f"// {self.cls}",
            "",
            "// params",
            "\n\t".join(tuple(f"//\t{k}={v}" for k, v in SafeIter(self, self.getParams().items()))),
            "",
            "// textures by slot",
            "\n\t".join(tuple(f"//\t{k}={v}" for k, v in SafeEnumerate(self, self.getTextureSlots()))),
            "",
        ]

    def getVMT(self, texturePaths: TexturePathDict):
        params = self.getParams()
        getScale = lambda x: 1 / float(params.get(x)) if x in params else 1
        vmt = self.getVMTcomments()

        if self.diffuse is not None:
            texType = TEXTURE_MASKED if self.cls.find("masked") != -1 else TEXTURE_GENERIC
            texturePaths.append(self.diffuse, texType, vmt, "basetexture")
            if self.detail1IsDiffuse():
                vmt.append(
                    f"$basetexturetransform center .5 .5 scale {getScale('detail1_tile_u')} "
                    f"{getScale('detail1_tile_v')} rotate 0 translate 0 0"
                )

        if self.normal is not None:
            texturePaths.append(self.normal, TEXTURE_NORMAL, vmt, "bumpmap")

        mask = self.mask
        detail = self.detail
        if len(detail) > 0 and (mask is None or self.isLayered()):
            tileParam = "detail2" if self.detail1IsDiffuse() else "detail1"
            mask = detail[0]
        else:
            tileParam = "mask"

        if mask is not None:
            texturePaths.append(mask, TEXTURE_GENERIC, vmt, "detail")
            vmt.append("$detailblendmode 4")
            vmt.append(f"$detailscale [{getScale(f'{tileParam}_tile_u')} {getScale(f'{tileParam}_tile_v')}]")
            if self.isLayered():
                vmt.append("$detailblendfactor 0.5")

            gamma = params.get(f"{tileParam}_gamma_end") or params.get(f"{tileParam}_gamma_start")
            if gamma is not None:
                gamma = float(gamma) * 2
                vmt.append(f"$detailtint {'{'} {gamma} {gamma} {gamma} {'}'}")

        if self.cls.find("glass") != -1:
            vmt.append("$translucent 1")
            vmt.append("$nocull 1")
        elif ("atest" in params and params["atest"] != "128") or self.cls.find("atest") != -1:
            vmt.append("$alphatest 1")
            vmt.append("$nocull 1")
        elif "two_sided" in params:
            vmt.append("$nocull 1")

        return "\n".join(('"VertexLitGeneric"', "{", "\t" + "\n\t".join(vmt), "}"))


class MaterialTemplateLibrary(Terminable):
    class Material(Terminable):
        def __repr__(self):
            return f"newmtl {self.material.getName()}\n{self.getFormattedParams()}"

        def __init__(self, material: MaterialData):
            self.material = material
            self.params = {}
            self._buildParams(texDir=None)

        def _buildParams(self, texDir: str = None):
            self.params = {}
            material = self.material
            cls = str(getattr(material, "cls", "") or "").lower()
            isGlass = "glass" in cls
            matParams = material.getParams()

            self.setParam("illum", 2)
            self.setParam("Ns", 32.0)

            diffuse_name, camo_name = getCamoPair(material)
            baked_name = bakedDiffuseName(diffuse_name, camo_name) if diffuse_name is not None else None
            glass_info = computeGlassLook(material, texDir) if isGlass else None

            if glass_info is not None:
                if glass_info["textured"]:
                    self.setParam("Kd", "1.000 1.000 1.000")
                    self.setParam("d", "1.000")
                    self.setParam("Ns", OBJ_GLASS_NS)
                    self.setParam("Ni", f"{glass_info['ior']:.2f}")
                else:
                    kd = glass_info["srgb"]
                    alpha = glass_info["alpha"]
                    self.setParam("Kd", f"{kd[0]:.3f} {kd[1]:.3f} {kd[2]:.3f}")
                    if glass_info["alpha_mode"] == "OPAQUE":
                        self.setParam("d", "1.000")
                    else:
                        self.setParam("d", f"{alpha:.3f}")
                        self.setParam("Tr", f"{1.0 - alpha:.3f}")
                    self.setParam("Ns", OBJ_GLASS_NS)
                    self.setParam("Pr", f"{glass_info['roughness']:.3f}")
                    self.setParam("Pm", f"{glass_info['metallic']:.3f}")
                    self.setParam("Ni", f"{glass_info['ior']:.2f}")
            elif "opacity" in matParams:
                self.setParam("d", matParams["opacity"])

            if diffuse_name is not None:
                if camo_name:
                    baked_ext = ".png"
                    if (
                        texDir
                        and not path.exists(path.join(texDir, CONVERTED_SUBDIR, baked_name + ".png"))
                        and path.exists(path.join(texDir, CONVERTED_SUBDIR, baked_name + ".dds"))
                    ):
                        baked_ext = ".dds"
                    kd_file = convertedRelPath(baked_name + baked_ext)
                    alpha_file = kd_file
                else:
                    kd_file = baked_name + ".dds"
                    alpha_file = kd_file
                    is_transparent_class = (
                        isGlass
                        or (alphaTestCutoff(material) is not None)
                        or ("alpha_blend" in cls)
                        or ("propeller" in cls)
                    )
                    if (not is_transparent_class) and OPAQUE_BAKE_FOR_MASK_ALPHA and texDir:
                        opaque_rel = makeOpaqueDiffuseForObj(path.join(texDir, kd_file))
                        if opaque_rel:
                            kd_file = opaque_rel
                self.setParam("map_Kd", "textures/" + kd_file)

                if alphaTestCutoff(material) is not None or ("alpha_blend" in cls) or ("propeller" in cls):
                    self.setParam("map_d", "textures/" + alpha_file)
                elif glass_info is not None and glass_info["textured"] and glass_info["alpha_mode"] == "BLEND":
                    self.setParam("map_d", "textures/" + alpha_file)

            if material.normal is not None:
                norm_tex = str(material.normal).split("*")[0]
                if norm_tex.lower().endswith(".dds"):
                    norm_tex = norm_tex[:-4]
                bm = f"-bm {OBJ_BUMP_STRENGTH:g} " if OBJ_BUMP_STRENGTH is not None else ""
                self.setParam("map_bump", bm + "textures/" + convertedRelPath(objNormalFile(norm_tex)))

                if hasGlossMetal(norm_tex, getattr(material, "cls", None)):
                    tag = "_glass" if isGlass else ""
                    self.setParam("map_Pr", "textures/" + convertedRelPath(norm_tex + tag + objRoughSuffix()))
                    self.setParam("map_Pm", "textures/" + convertedRelPath(norm_tex + tag + objMetalSuffix()))

        def refreshFromTextures(self, texDir: str):
            self._buildParams(texDir=texDir)

        def setParam(self, name, value):
            if value is not None:
                self.params[name] = value

        def getFormattedParams(self):
            return "".join(f"\t{k} {self.params[k]}\n" for k in SafeIter(self, self.params))

        def __exportDiffuse__(self, outpath: str, forceConvert: bool):
            seen: set[str] = set()
            all_texs = list(self.material.getTextureSlots()) + list(self.material.textures)
            if FIXED_SKIN_OVERLAYS:
                for slot in list(all_texs):
                    extra = FIXED_SKIN_OVERLAYS.get(str(slot).split("*")[0].lower()) if isinstance(slot, str) else None
                    if extra:
                        all_texs.append(extra)
            for slot in all_texs:
                if slot:
                    clean_name = str(slot).split("*")[0]
                    if clean_name and clean_name.lower() not in seen and not self.material.skipsCamoTexture(clean_name):
                        seen.add(clean_name.lower())
                        try:
                            self.material.exportTexture(clean_name, outpath, forceConvert=forceConvert)
                        except Exception as e:
                            print(f"[WARNING] Failed to export texture slot {clean_name}: {e}")

        def __exportNormal__(self, outpath: str, forceConvert: bool):
            self.material.exportTexture(self.material.normal, outpath, forceConvert=forceConvert)

        def exportTextures(self, outpath: str = getcwd(), forceConvert: bool = False):
            self.__exportDiffuse__(outpath, forceConvert)
            if self.material.normal is not None:
                self.__exportNormal__(outpath, forceConvert)

    def __init__(self, materials: list[MaterialData]):
        self.__mats = tuple(self.Material(material) for material in SafeIter(self, materials))

    def getMTL(self):
        return "".join(f"{v}" for v in SafeIter(self, self.__mats))

    def exportTextures(self, outpath: str = getcwd(), forceConvert: bool = False):
        log.log("Exporting MTL textures")
        log.addLevel()

        _tm = _time.perf_counter()
        _stages = {}

        def _lap(name):
            nonlocal _tm
            _now = _time.perf_counter()
            _stages[name] = _stages.get(name, 0.0) + (_now - _tm)
            _tm = _now

        def _report():
            log.log("OBJ texture timing: " + " | ".join(f"{k} {v:.1f} s" for k, v in _stages.items()))

        for mat in SafeIter(self, self.__mats):
            log.log(f"Exporting textures from {mat.material.getName()}")
            log.addLevel()
            mat.exportTextures(outpath, forceConvert)
            _lap("diffuse+normal files")
            log.subLevel()

        if OBJ_SRGB_PREENCODE:
            jobs = {}
            for mat in SafeIter(self, self.__mats):
                if mat.material.normal is not None:
                    normName = str(mat.material.normal).split("*")[0]
                    if normName.lower().endswith(".dds"):
                        normName = normName[:-4]
                    isGlass = "glass" in str(getattr(mat.material, "cls", "") or "").lower()
                    wantGloss = hasGlossMetal(normName, getattr(mat.material, "cls", None))
                    _, det_n, dsx, dsy, dstr = getMaterialDetailMaps(mat.material)
                    det_p = path.join(outpath, "textures", f"{det_n}.dds") if det_n else None
                    if det_p and not path.exists(det_p):
                        det_p = None
                    prev_std, prev_glass, prev_det, prev_sc, prev_str = jobs.get(
                        normName, (False, False, None, (4.0, 4.0), 0.85)
                    )
                    jobs[normName] = (
                        prev_std or (wantGloss and not isGlass),
                        prev_glass or (wantGloss and isGlass),
                        prev_det or det_p,
                        (dsx, dsy) if det_p and not prev_det else prev_sc,
                        dstr if det_p and not prev_det else prev_str,
                    )

            if jobs:
                from concurrent.futures import ThreadPoolExecutor

                workers = max(1, min(6, os.cpu_count() or 2))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    list(
                        pool.map(
                            lambda kv: buildObjNormalMaps(
                                path.join(outpath, "textures", f"{kv[0]}.dds"),
                                kv[1][0],
                                kv[1][1],
                                detailNormalPath=kv[1][2],
                                detailScale=kv[1][3],
                                detailStrength=kv[1][4],
                            ),
                            jobs.items(),
                        )
                    )
                _lap("normal + gloss/metal maps")
        else:
            for mat in SafeIter(self, self.__mats):
                if mat.material.normal is not None:
                    normName = str(mat.material.normal).split("*")[0]
                    if normName.lower().endswith(".dds"):
                        normName = normName[:-4]
                    normPath = path.join(outpath, "textures", f"{normName}.dds")
                    if OBJ_NORMAL_GLTF_PNG:
                        decodeNormalForGltf(normPath)
                    else:
                        decodeNormalForObj(normPath)
                    _lap("normal maps")

                    if hasGlossMetal(normName, getattr(mat.material, "cls", None)):
                        isGlass = "glass" in str(getattr(mat.material, "cls", "") or "").lower()
                        decodeGlossMetalForObj(normPath, isGlass=isGlass)
                        _lap("gloss/metal maps")

        texDir = path.join(outpath, "textures")
        pairs = {}
        detail_specs = {}
        for mat in SafeIter(self, self.__mats):
            diffuse, camo = getCamoPair(mat.material)
            if diffuse and camo:
                bname = bakedDiffuseName(diffuse, camo)
                pairs[bname] = (diffuse, camo)
                det_c, _, dsx, dsy, _ = getMaterialDetailMaps(mat.material)
                if det_c and bname not in detail_specs:
                    detail_specs[bname] = (det_c, dsx, dsy)

        if not pairs:
            log.log("Model does not use dynamic camo; skipping camouflage baking step.")
            _lap("camo pairs")
        else:
            log.log(f"Baking {len(pairs)} diffuse/camo combination(s)")
            try:
                bakeCamoPairs(texDir, pairs, detailSpecs=detail_specs, outExt=".png")
            except Exception as e:
                print(f"[WARNING] Automated baking routine encountered an issue: {e}")
            _lap("camo bake")

        for mat in SafeIter(self, self.__mats):
            mat.refreshFromTextures(texDir)

        _report()
        log.subLevel()


def computeMaterialNames(mats: list[MaterialData], parent: Terminable = None):
    log.log("Computing material names")
    log.addLevel()

    enumerateIt = (lambda x: SafeEnumerate(parent, x)) if parent is not None else (lambda x: enumerate(x))
    iterIt = (lambda x: SafeIter(parent, x)) if parent is not None else (lambda x: iter(x))

    for k, mat in enumerateIt(mats):
        log.log(f"Materials #{k}: {mat.getName()}")
        cnt = 1
        for mat2 in iterIt(mats):
            if mat is mat2:
                continue
            if mat.getName() == mat2.getName():
                if mat == mat2 and mat.cls == mat2.cls and mat.diff == mat2.diff and mat.par == mat2.par:
                    continue
                mat2.setName(mat2.getName() + f"_{cnt}")
                cnt += 1

    log.subLevel()


registerSkinOverrideResetHook(MaterialData.clearExportedTexturesCache)
