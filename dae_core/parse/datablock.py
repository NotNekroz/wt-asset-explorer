"""Binary DataBlock (BBF/SLIM) parser with compact flat-array storage and O(1) lazy subtree materialization."""

from array import array
from os import path
from struct import unpack_from
import sys

sys.path.append(path.dirname(path.dirname(path.abspath(__file__))))

import util.log as log
from util.enums import *
from util.fileread import *


def _read_vlq(buf: bytes, pos: int) -> tuple[int, int]:
    """Decode an unsigned LEB128 VLQ integer starting at buf[pos]; returns (value, new_pos)."""
    b = buf[pos]
    pos += 1
    if b < 0x80:
        return b, pos
    res = b & 0x7F
    shift = 7
    while True:
        b = buf[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if b < 0x80:
            return res, pos
        shift += 7


class DataBlock:
    __slots__ = (
        "_DataBlock__nameId",
        "_DataBlock__paramsCount",
        "_DataBlock__blocksCount",
        "_DataBlock__firstBlockId",
        "_DataBlock__ofs",
        "_DataBlock__parent",
        "_DataBlock__sharedBlk",
        "_DataBlock__dataBlocks",
        "_childrenLoaded",
    )

    def __init__(
        self,
        nameId: int,
        paramsCount: int,
        blocksCount: int,
        firstBlockId: int,
        ofs: int,
        sharedBlk=None,
        parent=None,
        lazy: bool = False,
    ):
        self.__nameId = nameId
        self.__paramsCount = paramsCount
        self.__blocksCount = blocksCount
        self.__firstBlockId = firstBlockId
        self.__ofs = ofs
        self.__parent: DataBlock = parent
        self.__sharedBlk: SharedDataBlock = sharedBlk
        self.__dataBlocks: list[DataBlock] = []
        self._childrenLoaded = not lazy

    def __repr__(self):
        return (
            f"<blk nid={self.__nameId} pcnt={self.__paramsCount} "
            f"bcnt={self.__blocksCount} fblock={self.__firstBlockId} ofs={self.__ofs}>"
        )

    def _ensureChildren(self):
        if not self._childrenLoaded:
            self._childrenLoaded = True
            if self.__blocksCount > 0 and self.__sharedBlk is not None:
                sb = self.__sharedBlk
                fb = self.__firstBlockId
                nids = sb._nameIds
                pcnts = sb._paramsCounts
                bcnts = sb._blocksCounts
                fblks = sb._firstBlockIds
                ofss = sb._paramOfss
                append = self.__dataBlocks.append
                for idx in range(fb, fb + self.__blocksCount):
                    append(
                        DataBlock(
                            nids[idx],
                            pcnts[idx],
                            bcnts[idx],
                            fblks[idx],
                            ofss[idx],
                            sb,
                            self,
                            lazy=True,
                        )
                    )

    def debug(self, indent: str = ""):
        result = f"{indent}{self.getName()}:{self}\n"
        for i in range(self.getParamsCount()):
            param = self.getParamById(i)
            result += f"{indent}\t{self.getParamNameByFlags(param[0])}: {param[1]} ({hex(param[0])})\n"
        for blk in self.getChildren():
            result += blk.debug(indent + "\t")
        return result

    def addDataBlock(self, blk):
        blk.__parent = self
        self.__dataBlocks.append(blk)

    def getNameId(self):
        return self.__nameId

    def getOfs(self):
        return self.__ofs

    def getParamsCount(self):
        return self.__paramsCount

    def getblocksCount(self):
        return self.__blocksCount

    def getFirstBlockId(self):
        return self.__firstBlockId

    def getParent(self):
        return self.__parent

    def getChildren(self):
        self._ensureChildren()
        return self.__dataBlocks

    def getIsEmpty(self):
        return self.__blocksCount == 0

    def getIsFull(self):
        return self.__blocksCount == len(self.__dataBlocks)

    def setSharedBlk(self, sharedBlk):
        self.__sharedBlk = sharedBlk

    def getName(self):
        return self.__sharedBlk.getBlockName(self.__nameId - 1)

    def getBlock(self, index: int):
        self._ensureChildren()
        return self.__dataBlocks[index]

    def getByName(self, index: str):
        self._ensureChildren()
        names = self.__sharedBlk.sharedNameMap
        for blk in self.__dataBlocks:
            if names[blk.__nameId - 1] == index:
                return blk
        return None

    def getParamName(self, pId: int):
        if pId < 0 or pId >= self.__paramsCount:
            raise IndexError(pId)
        flags = unpack_from("<I", self.__sharedBlk._paramsBuf, self.__ofs + pId * 8)[0]
        return self.__sharedBlk.sharedNameMap[(flags & 0x0FFFFFF) - 1]

    def getParamNameByFlags(self, flags: int):
        return self.__sharedBlk.sharedNameMap[(flags & 0x0FFFFFF) - 1]

    def getParamByName(self, name: str):
        nameMap = self.__sharedBlk.sharedNameMap
        for i in range(self.__paramsCount):
            param = self.getParamById(i)
            if nameMap[(param[0] & 0x0FFFFFF) - 1] == name:
                return param
        raise IndexError(name)

    def getParamById(self, pId: int):
        if pId < 0 or pId >= self.__paramsCount:
            raise IndexError(pId)

        sb = self.__sharedBlk
        flags, val = unpack_from("<II", sb._paramsBuf, self.__ofs + pId * 8)
        blockType = flags & 0xF000000

        if blockType == 0x1000000:
            data = sb.paramsData
            end = data.find(b"\x00", val)
            val = data[val:end].decode("ascii", errors="ignore") if end != -1 else data[val:].decode("ascii", errors="ignore")
        elif blockType == 0x2000000:
            pass
        elif blockType == 0x6000000:
            val = unpack_from("<ffff", sb.paramsData, val)
        elif blockType == 0x9000000:
            val = True
        else:
            log.log(f"{self.getName()}: Unknown flags {hex(flags)} val={val} ofs={self.__ofs}", LOG_WARN)

        return (flags, val)


class SharedDataBlock(DataBlock):
    """Root DataBlock storing flat C-arrays for all child blocks and an O(1) root name lookup table."""

    def __init__(
        self,
        root_pcnt: int,
        root_bcnt: int,
        root_fblk: int,
        sharedNames: tuple[str, ...],
        paramsData: bytes,
        paramsBuf: bytes,
        nameIds: array,
        paramsCounts: array,
        blocksCounts: array,
        firstBlockIds: array,
        paramOfss: array,
    ):
        super().__init__(0, root_pcnt, root_bcnt, root_fblk, 0, self, None, lazy=True)
        self.sharedNameMap: tuple[str, ...] = sharedNames
        self.paramsData: bytes = paramsData
        self._paramsBuf: bytes = paramsBuf
        self.params = BinFile(paramsBuf)

        self._nameIds = nameIds
        self._paramsCounts = paramsCounts
        self._blocksCounts = blocksCounts
        self._firstBlockIds = firstBlockIds
        self._paramOfss = paramOfss

        # O(1) lookup table for top-level children (model names in dynModelDesc / riDesc)
        root_map: dict[str, int] = {}
        for idx in range(root_fblk, root_fblk + root_bcnt):
            nid = nameIds[idx] - 1
            if 0 <= nid < len(sharedNames):
                nm = sharedNames[nid]
                if nm not in root_map:
                    root_map[nm] = idx
        self._rootMap = root_map
        self._rootCache: dict[int, DataBlock] = {}

    def getBlockName(self, index: int):
        return self.sharedNameMap[index]

    def getByName(self, index: str):
        idx = self._rootMap.get(index)
        if idx is None:
            raise IndexError(index)
        blk = self._rootCache.get(idx)
        if blk is None:
            blk = DataBlock(
                self._nameIds[idx],
                self._paramsCounts[idx],
                self._blocksCounts[idx],
                self._firstBlockIds[idx],
                self._paramOfss[idx],
                self,
                self,
                lazy=True,
            )
            self._rootCache[idx] = blk
        return blk


def loadDataBlock(file: BinFile) -> SharedDataBlock:
    """Fast flat-array DataBlock parser (avoids allocating hundreds of thousands of DataBlock objects)."""
    buf = file.getData()
    pos = file.tell()
    pos += 1  # magic byte

    baseNamesNum, pos = _read_vlq(buf, pos)
    baseNamesSize, pos = _read_vlq(buf, pos)

    sharedNames = tuple(buf[pos + 2 : pos + baseNamesSize].decode("utf-8", errors="ignore").split("\x00")[:-1])
    pos += baseNamesSize

    blocksCount, pos = _read_vlq(buf, pos)
    paramsCount, pos = _read_vlq(buf, pos)
    dataSize, pos = _read_vlq(buf, pos)
    dataStart = pos

    paramsData = buf[pos : pos + dataSize]
    pos += dataSize
    paramsBuf = buf[pos : pos + paramsCount * 8]
    pos += paramsCount * 8

    log.log(f"Names count:  {baseNamesNum}")
    log.log(f"Blocks count: {blocksCount}")
    log.log(f"Params count:\t{paramsCount} @ {dataStart + dataSize}")
    log.log(f"Data size:\t{dataSize}")
    log.log(f"Data offset:  {dataStart}")
    log.log(f"Parsing {blocksCount} blocks...")

    nameIds = array("I", [0]) * blocksCount
    paramsCounts = array("I", [0]) * blocksCount
    blocksCounts = array("I", [0]) * blocksCount
    firstBlockIds = array("I", [0]) * blocksCount
    paramOfss = array("I", [0]) * blocksCount

    p_ofs = 0
    f_blk = 0
    buf_len = len(buf)

    for i in range(blocksCount):
        # Inline single-byte fast path for VLQ (most block metadata fits in 1-2 bytes)
        b = buf[pos]
        pos += 1
        if b < 0x80:
            nid = b
        else:
            nid = b & 0x7F
            sh = 7
            while True:
                b = buf[pos]
                pos += 1
                nid |= (b & 0x7F) << sh
                if b < 0x80:
                    break
                sh += 7

        b = buf[pos]
        pos += 1
        if b < 0x80:
            pcnt = b
        else:
            pcnt = b & 0x7F
            sh = 7
            while True:
                b = buf[pos]
                pos += 1
                pcnt |= (b & 0x7F) << sh
                if b < 0x80:
                    break
                sh += 7

        b = buf[pos]
        pos += 1
        if b < 0x80:
            bcnt = b
        else:
            bcnt = b & 0x7F
            sh = 7
            while True:
                b = buf[pos]
                pos += 1
                bcnt |= (b & 0x7F) << sh
                if b < 0x80:
                    break
                sh += 7

        if bcnt != 0:
            b = buf[pos]
            pos += 1
            if b < 0x80:
                f_blk = b
            else:
                f_blk = b & 0x7F
                sh = 7
                while True:
                    b = buf[pos]
                    pos += 1
                    f_blk |= (b & 0x7F) << sh
                    if b < 0x80:
                        break
                    sh += 7

        nameIds[i] = (nid - 1) & 0xFFFFFFFF
        paramsCounts[i] = pcnt
        blocksCounts[i] = bcnt
        firstBlockIds[i] = f_blk
        paramOfss[i] = p_ofs
        p_ofs += 8 * pcnt

    if pos <= buf_len:
        file.seek(pos, 0)

    log.log(f"Building datablocks @ {pos}...")

    return SharedDataBlock(
        paramsCounts[0],
        blocksCounts[0],
        firstBlockIds[0],
        sharedNames,
        paramsData,
        paramsBuf,
        nameIds,
        paramsCounts,
        blocksCounts,
        firstBlockIds,
        paramOfss,
    )
