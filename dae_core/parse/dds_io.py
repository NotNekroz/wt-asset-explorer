"""DDSx container parsing, fast DDS RGBA decoding, and sRGB color transfer helpers."""

from ctypes import create_string_buffer
from os import getcwd, path
from struct import pack, pack_into as packInto, unpack
import subprocess
import sys
import tempfile

from PIL import Image

sys.path.append(path.dirname(path.dirname(path.abspath(__file__))))

import util.log as log
from util.decompression import lzmaDecompress, oodleDecompress, zlibDecompress, zstdDecompress
from util.enums import *
from util.fileread import *
from util.terminable import Pack, Packed, SafeRange, SafeReversed

DDSX_HEADER_SIZE = 0x20


def _findTexconv() -> str:
    try:
        from util.misc import ROOT_FOLDER

        candidate = path.join(ROOT_FOLDER, "texconv.exe")
        if path.exists(candidate):
            return candidate
    except Exception:
        pass
    return "texconv.exe"


def _texconv_convert_dds_bytes(dds_bytes: bytes, output_format: str = "DDS"):
    try:
        import shutil

        texconv_path = _findTexconv()
        if not path.exists(texconv_path) and not shutil.which(texconv_path):
            print("[ERROR] texconv.exe not found!")
            return None

        with tempfile.TemporaryDirectory() as tmpdir:
            in_file = path.join(tmpdir, "input.dds")
            with open(in_file, "wb") as f:
                f.write(dds_bytes)

            cmd = [texconv_path, "-y", "-ft", output_format.lower()]
            if output_format.upper() == "DDS":
                cmd.extend(["-f", "R8G8B8A8_UNORM", "-dx9"])
            cmd.extend(["-o", tmpdir, in_file])
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if result.returncode != 0:
                print("[texconv FAIL]")
                print(result.stderr.decode(errors="ignore"))
                return None

            out_file = path.join(tmpdir, f"input.{output_format.lower()}")
            if not path.exists(out_file):
                print("[texconv ERROR] Output file missing")
                return None

            with open(out_file, "rb") as f:
                return f.read()
    except Exception as e:
        print(f"[texconv EXCEPTION] {e}")
        return None


class DDSx(Packed):
    class Header:
        def __repr__(self):
            return f"<DDSxHeader {self.getFormattedData()}>"

        def getFormattedData(self):
            return f"{self.d3dformat} {self.w}x{self.h}"

        def __init__(self, stream):
            if hasattr(stream, "read"):
                raw = stream.read(32)
            elif isinstance(stream, (bytes, bytearray)):
                raw = stream
            else:
                raw = bytes(stream)

            if len(raw) < 32:
                raise ValueError(f"DDSx header expected 32 bytes, got {len(raw)}")

            (
                label_b,
                fmt_b,
                val_cMethod_flags,
                self.w,
                self.h,
                self.levels,
                self.hqPartLevels,
                self.depth,
                self.bitsPerPixel,
                lq_mq,
                dxt_uq,
                self.memSz,
                self.packedSz,
            ) = unpack("<4s4sIHHBBHHBBII", raw[:32])

            self.label = label_b.decode("latin1", errors="ignore")
            self.d3dformat = fmt_b.decode("latin1", errors="ignore")

            self.cMethod = (val_cMethod_flags >> 24) & 0xFF
            self.flags = val_cMethod_flags & 0xFFFFFF

            self.lQmip = (lq_mq >> 4) & 0xF
            self.mQmip = lq_mq & 0xF

            self.dxtShift = (dxt_uq >> 4) & 0xF
            self.uQmip = dxt_uq & 0xF

        def getBin(self):
            label_b = self.label.encode("latin1") if isinstance(self.label, str) else self.label
            fmt_b = self.d3dformat.encode("latin1") if isinstance(self.d3dformat, str) else self.d3dformat
            return pack(
                "4s4sIHHBBHHBBII",
                label_b,
                fmt_b,
                self.cMethod * 0x1000000 + self.flags,
                self.w,
                self.h,
                self.levels,
                self.hqPartLevels,
                self.depth,
                self.bitsPerPixel,
                self.lQmip * 0x10 + self.mQmip,
                self.dxtShift * 0x10 + self.uQmip,
                self.memSz,
                self.packedSz,
            )

    __FLAGS = {
        "FLG_ADDRU_MASK": 0xF,
        "FLG_ADDRV_MASK": 0xF0,
        "FLG_ARRTEX": 0x200_000,
        "FLG_COMPR_MASK": 0xE0_000_000,
        "FLG_CONTIGUOUS_MIP": 0x100,
        "FLG_CUBTEX": 0x800,
        "FLG_GAMMA_EQ_1": 0x8_000,
        "FLG_GENMIP_BOX": 0x2_000,
        "FLG_GENMIP_KAIZER": 0x4_000,
        "FLG_GLES3_TC_FMT": 0x100_000,
        "FLG_HASBORDER": 0x400,
        "FLG_HOLD_SYSMEM_COPY": 0x10_000,
        "FLG_HQ_PART": 0x80_000,
        "FLG_NEED_PAIRED_BASETEX": 0x20_000,
        "FLG_VOLTEX": 0x1_000,
        "FLG_REV_MIP_ORDER": 0x40_0,
        "FLG_NONPACKED": 0x200,
        "FLG_ZSTD": 0x20_000_000,
        "FLG_7ZIP": 0x40_000_000,
        "FLG_OODLE": 0x60_000_000,
        "FLG_ZLIB": 0x80_000_000,
    }

    __DXT_FORMATS = (b"DXT1", b"DXT3", b"DXT5", b"BC7 ", b"ATI1", b"ATI2")

    __DDS_HEADER = (
        0x44, 0x44, 0x53, 0x20, 0x7C, 0x00, 0x00, 0x00,
        0x07, 0x10, 0x08, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x20, 0x00, 0x00, 0x00,
        0x04, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x10, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    )

    __DDS_2_HEADER = (
        0x44, 0x44, 0x53, 0x20, 0x7C, 0x00, 0x00, 0x00,
        0x07, 0x10, 0x08, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x20, 0x00, 0x00, 0x00,
        0x04, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x10, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x62, 0x00, 0x00, 0x00, 0x03, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00,
    )

    __DX10_FORMATS = (b"BC7 ", b"BC7 ")

    @classmethod
    @property
    def classIconName(self) -> str:
        return "asset_tex.bmp"

    @classmethod
    @property
    def classNiceName(cls) -> str:
        return "DDSx"

    @classmethod
    @property
    def fileExtension(cls) -> str:
        return "ddsx"

    def __repr__(self):
        return f"<DDsX {self.name}: {self.__header.getFormattedData()}>"

    def __init__(
        self,
        filePath: str,
        name: str = None,
        size: int = 0,
        dataOffset: int = DDSX_HEADER_SIZE,
        header: Header = None,
    ):
        super().__init__(filePath, name, size, dataOffset)
        self._setName(self.name.split("*")[0].split("$")[0])

        if dataOffset == DDSX_HEADER_SIZE:
            self.__singleFile = True
            if header is None:
                with open(self.filePath, "rb") as file:
                    header = self.Header(BinFile(file.read(DDSX_HEADER_SIZE)))
        elif header is None:
            raise NotImplementedError(f"Missing header for packed DDSx (ofs={dataOffset})")
        else:
            self.__singleFile = False

        self.__header = header
        self._setSize(self.__header.packedSz)
        self._setValid()

    def __decompress__(self, data: bytes):
        cMethod = self.__header.cMethod
        log.log(f"Decompressing {self.__header.memSz}b using {cMethod=}")

        if cMethod == 0x20:
            data = zstdDecompress(data)
        elif cMethod == 0x60:
            data = oodleDecompress(data, maxOriginalSize=self.__header.memSz)
        elif cMethod == 0x80:
            data = zlibDecompress(data)
        elif cMethod == 0x40:
            data = lzmaDecompress(data)

        return data

    def getPixelCnt(self):
        return self.__header.w * self.__header.h

    def _isKnownMipFormat(self, dxtVersion: bytes) -> bool:
        return dxtVersion in (b"DXT1", b"ATI1", b"DXT3", b"DXT5", b"BC7 ", b"ATI2") or bool(self.__header.bitsPerPixel)

    def getMipSize(self, width: int, height: int, dxtVersion: bytes):
        w = max(1, width)
        h = max(1, height)
        dxtSize = max(1, (w + 3) // 4) * max(1, (h + 3) // 4)

        if dxtVersion in (b"DXT1", b"ATI1"):
            return dxtSize * 8
        elif dxtVersion in (b"DXT3", b"DXT5", b"BC7 ", b"ATI2"):
            return dxtSize * 16
        elif self.__header.bitsPerPixel:
            return w * h * max(1, self.__header.bitsPerPixel // 8)
        else:
            log.log(f"Unknown DXT version {dxtVersion}, using uncompressed byte size", LOG_WARN)
            return w * h * max(1, self.__header.bitsPerPixel // 8)

    def getData(self):
        return self.__decompress__(self.getBin().read())

    def save(self, output: str = getcwd()):
        self._save(output, self.__header.getBin() + self.getBin().read())

    def getDDS(self):
        log.log(f"Converting {self.name} to DDS")
        log.addLevel()

        d3dformat = self.__header.d3dformat
        if isinstance(d3dformat, str):
            d3dformat = d3dformat.encode("latin1", errors="ignore")

        w, h = self.__header.w, self.__header.h
        log.log(f"cMethod       =\t{hex(self.__header.cMethod)}")
        log.log(f"D3D Format    =\t{d3dformat}")
        log.log(f"Resolution    =\t{w}x{h}")

        data = self.getData()

        if self.__header.flags & 0x40000:
            log.log("Found reversed mip order")
            pos = 0
            images = []
            for level in SafeRange(self, self.__header.levels - 1, -1, -1):
                width = max(1, w // (2 ** level))
                height = max(1, h // (2 ** level))
                size = self.getMipSize(width, height, d3dformat)
                images.append(data[pos:pos + size])
                pos += size

            data = bytearray()
            for image in SafeReversed(self, images):
                data.extend(image)

        # Count complete mip levels actually present in `data` (HQ-part DDSx files often carry
        # fewer mip levels than header.levels, plus optional trailing metadata bytes).
        top_mip_sz = self.getMipSize(w, h, d3dformat)
        max_levels = max(1, int(self.__header.levels or 1))
        if self._isKnownMipFormat(d3dformat):
            actual_levels = 0
            valid_bytes = 0
            mw, mh = w, h
            for _ in range(max_levels):
                msz = self.getMipSize(mw, mh, d3dformat)
                if valid_bytes + msz > len(data):
                    break
                valid_bytes += msz
                actual_levels += 1
                if mw == 1 and mh == 1:
                    break
                mw = max(1, mw >> 1)
                mh = max(1, mh >> 1)
            if actual_levels == 0:
                actual_levels = 1
                valid_bytes = len(data)
            elif valid_bytes < len(data):
                data = data[:valid_bytes]
        else:
            actual_levels = max_levels

        flags = 0x00081007 | (0x00020000 if actual_levels > 1 else 0)
        caps = 0x00001000 | (0x00400008 if actual_levels > 1 else 0)
        if d3dformat in self.__DX10_FORMATS:
            log.log("Found DX10 texture")
            ddsData = create_string_buffer(0x94)
            packInto("148B", ddsData, 0, *self.__DDS_2_HEADER)
            packInto("I", ddsData, 0x08, flags)
            packInto("I", ddsData, 0xC, h)
            packInto("I", ddsData, 0x10, w)
            packInto("I", ddsData, 0x14, top_mip_sz)
            packInto("I", ddsData, 0x1C, actual_levels)
            packInto("4s", ddsData, 0x54, b"DX10")
            packInto("I", ddsData, 0x6C, caps)
        else:
            ddsData = create_string_buffer(0x80)
            packInto("128B", ddsData, 0, *self.__DDS_HEADER)
            packInto("I", ddsData, 0x08, flags)
            packInto("I", ddsData, 0xC, h)
            packInto("I", ddsData, 0x10, w)
            packInto("I", ddsData, 0x14, top_mip_sz)
            packInto("I", ddsData, 0x1C, actual_levels)
            packInto("4s", ddsData, 0x54, d3dformat)
            packInto("I", ddsData, 0x6C, caps)

        data = ddsData.raw + data
        log.log(f"Done: final size = {len(data)}")
        log.subLevel()
        return data

    @property
    def isSingleFile(self):
        return self.__singleFile

    def getParentName(self):
        if self.isSingleFile:
            return path.basename(path.dirname(self.filePath))
        fName = path.basename(self.filePath).split(".")[0]
        if fName.endswith("-hq"):
            fName = fName[:-3]
        if fName.startswith("hq_tex"):
            fName = fName[7:]
        return fName

    def exportDDS(self, output: str = getcwd()):
        fileName = f"{self.name}.dds"
        output = path.normpath(f"{output}\\{fileName}")
        log.log(f"Saving {fileName}")
        log.addLevel()

        binData = self.getDDS()
        with open(output, "wb") as file:
            file.write(binData)

        log.log(f"Wrote {len(binData)} bytes to {output}")
        log.subLevel()


class DDSxTexturePack2(Pack):
    @classmethod
    @property
    def classIconName(self) -> str:
        return "folder_dxp.bmp"

    @classmethod
    @property
    def classNiceName(cls) -> str:
        return "DDSx Texture Pack"

    @classmethod
    @property
    def fileExtension(cls) -> str:
        return "dxp.bin"

    def __init__(self, filePath: str, name: str = None):
        super().__init__(filePath, name)
        self.__readFile__()
        self._setValid()
        self.__pulledAll = False

    def __readFile__(self):
        with open(self.filePath, "rb") as f:
            f.seek(0x8, 1)
            fileCnt = readInt(f)
            file = BinFile(f.read(readInt(f)))

        nameMapIndiciesOfs = readInt(file)
        nameMapIndiciesCnt = readInt(file)

        file.seek(8, 1)
        self.__ddsxHeadersOfs = readInt(file)
        if readInt(file) != fileCnt:
            raise Exception("ddsxHeader cnt != fileCnt")

        file.seek(8, 1)
        self.__ddsxRecordsOfs = readInt(file) + 0xC
        if readInt(file) != fileCnt:
            raise Exception("ddsxRecord cnt != fileCnt")

        file.seek(0x10, 1)
        self.__nameMap = readNameMap(file, nameMapIndiciesCnt, nameMapIndiciesOfs, 0x38, self, True)

        self.__files: list[DDSx] = []
        for i in SafeRange(self, fileCnt):
            ddsx = self.__readDDSx__(file, i)
            if ddsx is not None:
                self.__files.append(ddsx)

        file.close()

    def __readDDSx__(self, file: BinFile, id: int):
        name = self.__nameMap[id]
        log.log(f"Pulling {id}:{name} from {self.name}.dxp.bin")
        log.addLevel()

        file.seek(self.__ddsxHeadersOfs + id * DDSX_HEADER_SIZE, 0)
        header = DDSx.Header(BinFile(file.read(DDSX_HEADER_SIZE)))

        ddsx = None
        if header.packedSz == 0:
            log.log("Ignoring null sized DDSx")
        else:
            file.seek(self.__ddsxRecordsOfs + id * 0x18, 0)
            offset = readInt(file)
            ddsx = DDSx(self.filePath, name, header.memSz, offset, header)

        log.subLevel()
        return ddsx

    @staticmethod
    def peekNames(filePath: str) -> list[str]:
        """Reads only the name table of a dxp.bin (no DDSx objects) for fast indexing."""
        with open(filePath, "rb") as f:
            f.seek(0x8, 1)
            readInt(f)
            file = BinFile(f.read(readInt(f)))

        nameMapIndiciesOfs = readInt(file)
        nameMapIndiciesCnt = readInt(file)

        file.seek(8, 1)
        readInt(file)
        readInt(file)
        file.seek(8, 1)
        readInt(file)
        readInt(file)
        file.seek(0x10, 1)

        return readNameMap(file, nameMapIndiciesCnt, nameMapIndiciesOfs, 0x38, None, True)

    @staticmethod
    def peekEntries(filePath: str) -> list[tuple[str, int, bytes]]:
        """Fast header-only reader returning [(name, data_offset, header_32bytes)] for every non-empty DDSx."""
        from struct import unpack_from

        with open(filePath, "rb") as f:
            f.seek(0x8)
            file_cnt, hdr_sz = unpack("<II", f.read(8))
            buf = f.read(hdr_sz)

        name_ofs, name_cnt = unpack_from("<II", buf, 0)
        ddsx_hdr_ofs, hdr_cnt = unpack_from("<II", buf, 16)
        ddsx_rec_ofs_raw, rec_cnt = unpack_from("<II", buf, 32)
        if hdr_cnt != file_cnt or rec_cnt != file_cnt:
            raise ValueError("dxp header/record count mismatch")
        ddsx_rec_ofs = ddsx_rec_ofs_raw + 0xC

        # Names: uint64 offsets (8 bytes each, relative to 0x38 in the buffer? Wait: readNameMap uses ofs - 0x38? Let's match exact readNameMap!)
        names = []
        pos = name_ofs
        for _ in range(name_cnt):
            str_ofs = unpack_from("<Q", buf, pos)[0]
            pos += 8
            zero = buf.find(b"\x00", str_ofs)
            names.append(buf[str_ofs:zero].decode("utf-8", errors="ignore"))

        entries = []
        for i in range(file_cnt):
            h_pos = ddsx_hdr_ofs + i * DDSX_HEADER_SIZE
            hdr_bytes = buf[h_pos : h_pos + DDSX_HEADER_SIZE]
            packed_sz = unpack_from("<I", hdr_bytes, 28)[0]
            if packed_sz == 0:
                continue
            data_ofs = unpack_from("<I", buf, ddsx_rec_ofs + i * 0x18)[0]
            entries.append((names[i], data_ofs, hdr_bytes))
        return entries

    def getDDSxById(self, id: int):
        assert 0 <= id < len(self.__files)
        return self.__files[id]

    def getDDSxByName(self, name: str):
        clean_target = name.split("*")[0].split("$")[0]
        for ddsx in self.__files:
            if ddsx.name == name or ddsx.name == clean_target:
                return ddsx
        return None

    def getPackedFiles(self) -> list[DDSx]:
        return self.__files


_SRGB_LUT = []
_SRGB_TO_LIN_LUT = []
_LIN_TO_SRGB_LUT = []


def srgbEncodeU8(arr):
    """uint8 array of linear values (0..255 = 0..1) -> uint8 sRGB codes."""
    import numpy as np

    if not _SRGB_LUT:
        x = np.arange(256, dtype=np.float64) / 255.0
        y = np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1.0 / 2.4) - 0.055)
        _SRGB_LUT.append(np.clip(np.rint(y * 255.0), 0, 255).astype(np.uint8))

    return _SRGB_LUT[0][arr]


def srgbDecodeU8ToLinearF32(arr):
    """uint8 sRGB array (0..255) -> float32 linear array (0.0..1.0) via 256-entry LUT."""
    import numpy as np

    if not _SRGB_TO_LIN_LUT:
        x = np.arange(256, dtype=np.float64) / 255.0
        y = np.where(x <= 0.04045, x / 12.92, np.power((x + 0.055) / 1.055, 2.4))
        _SRGB_TO_LIN_LUT.append(y.astype(np.float32))

    return _SRGB_TO_LIN_LUT[0][arr]


def linearF32ToSrgbU8(arr):
    """float32 linear array (0.0..1.0) -> uint8 sRGB codes (0..255) via 16385-entry LUT."""
    import numpy as np

    if not _LIN_TO_SRGB_LUT:
        x = np.linspace(0.0, 1.0, 16385, dtype=np.float64)
        y = np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1.0 / 2.4) - 0.055)
        _LIN_TO_SRGB_LUT.append(np.clip(np.rint(y * 255.0), 0, 255).astype(np.uint8))

    idx = np.clip(arr, 0.0, 1.0) * 16384.0 + 0.5
    return _LIN_TO_SRGB_LUT[0][idx.astype(np.int32)]


def srgbToLinear(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _loadDdsImage(ddsPath: str, tmpDir: str):
    """Opens a DDS as RGBA via Pillow first and texconv->PNG as fallback. Temp files stay in tmpDir."""
    try:
        img = Image.open(ddsPath)
        img.load()
        return img.convert("RGBA")
    except Exception:
        pass

    try:
        subprocess.run(
            [_findTexconv(), "-y", "-ft", "png", "-o", tmpDir, ddsPath],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        png = path.join(tmpDir, path.splitext(path.basename(ddsPath))[0] + ".png")
        if path.exists(png):
            img = Image.open(png)
            img.load()
            return img.convert("RGBA")
    except Exception as e:
        print(f"[WARNING] Could not read {ddsPath}: {e}")

    return None


def readDdsRgba(ddsPath: str):
    """Fast reader for UNCOMPRESSED 24/32-bit DDS files -> (h, w, 4) uint8 RGBA. Returns None otherwise."""
    import numpy as np

    try:
        with open(ddsPath, "rb") as f:
            head = f.read(128)
            if len(head) < 128 or head[:4] != b"DDS ":
                return None

            h, w = unpack("<II", head[12:20])
            pfFlags, fourcc, bits, rm, gm, bm, am = unpack("<I4sIIIII", head[80:108])

            if fourcc == b"DX10" or not (pfFlags & 0x40) or bits not in (24, 32):
                return None

            bpp = bits // 8
            raw = f.read(w * h * bpp)

        if len(raw) < w * h * bpp:
            return None

        arr = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, bpp)

        def chan(mask):
            if mask == 0:
                return None
            idx = (mask.bit_length() - 1) // 8
            return arr[..., idx] if idx < bpp and mask in (0xFF << (8 * idx),) else False

        r, g, b, a = chan(rm), chan(gm), chan(bm), chan(am)
        if r is None or g is None or b is None or r is False or g is False or b is False or a is False:
            return None

        out = np.empty((h, w, 4), dtype=np.uint8)
        out[..., 0], out[..., 1], out[..., 2] = r, g, b
        out[..., 3] = 255 if a is None else a
        return out
    except Exception:
        return None


def _loadDdsArray(ddsPath: str, tmpDir: str):
    """DDS -> (h, w, 4) uint8 RGBA ndarray via fast reader, falling back to Pillow/texconv."""
    import numpy as np

    arr = readDdsRgba(ddsPath)
    if arr is not None:
        return arr

    img = _loadDdsImage(ddsPath, tmpDir)
    return np.asarray(img) if img is not None else None


def readRgbaImage(ddsPath: str):
    """Load an image (DDS or Pillow-supported) as (h, w, 4) uint8 RGBA ndarray."""
    import numpy as np

    arr = readDdsRgba(ddsPath)
    if arr is not None:
        return arr
    try:
        with Image.open(ddsPath) as im:
            return np.asarray(im.convert("RGBA"))
    except Exception:
        if str(ddsPath).lower().endswith(".dds"):
            with tempfile.TemporaryDirectory() as tmp:
                try:
                    subprocess.run(
                        [_findTexconv(), "-y", "-ft", "png", "-o", tmp, ddsPath],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    png = path.join(tmp, path.splitext(path.basename(ddsPath))[0] + ".png")
                    if path.exists(png):
                        with Image.open(png) as im:
                            return np.asarray(im.convert("RGBA"))
                except Exception:
                    pass
        raise
