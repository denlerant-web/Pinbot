"""Second pass for suspected re-encodes: compare moving frames from short MP4 prefixes."""
import functools
import subprocess

from . import db, trends

LIMIT = 2 * 1024 * 1024


@functools.lru_cache(maxsize=1)
def decoder():
    from imageio_ffmpeg import get_ffmpeg_exe
    return get_ffmpeg_exe()


def frames(data):
    # No filesystem/network inputs. Limit compressed input, allocations, output frames and runtime.
    cmd = [decoder(), "-v","error","-nostdin","-protocol_whitelist","pipe","-max_alloc","33554432",
           "-threads","1","-filter_threads","1","-f","mov","-i","pipe:0","-an","-sn","-dn",
           "-vf","fps=2,scale=17:16:flags=area,format=gray","-frames:v","6",
           "-threads","1","-f","rawvideo","pipe:1"]
    raw = subprocess.run(cmd, input=data[:LIMIT], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, timeout=5, env={"PATH":"/usr/bin:/bin"}).stdout
    result = []
    for i in range(0,len(raw)-271,272):
        part = raw[i:i+272]
        bits = sum((part[17*y+x] > part[17*y+x+1]) << (16*y+x) for y in range(16) for x in range(16))
        if max(part)-min(part) >= 55 and 42 < bits.bit_count() < 214:
            result.append(f"{bits:064x}")
        else:
            result.append("-")
    return ",".join(result)


def matches(a, b):
    if not a or not b:
        return False
    pairs = [(int(x,16),int(y,16)) for x,y in zip(a.split(","), b.split(",")) if x!="-" and y!="-"]
    close = [x for x,y in pairs if (x^y).bit_count() <= 24]
    return (len(close) >= 3 and len(close) >= .75*len(pairs)
            and max((close[0]^x).bit_count() for x in close) >= 12)


def sequence(http, url):
    if not trends.cdn(url):
        return ""
    try:
        with http.stream("GET",url,headers={"Range":f"bytes=0-{LIMIT-1}","Accept-Encoding":"identity"},
                         timeout=5,follow_redirects=False) as response:
            if response.status_code not in (200,206):
                return ""
            data = bytearray()
            for chunk in response.iter_bytes(65536):
                data.extend(chunk)
                if len(data) >= LIMIT:
                    break
        return frames(data)
    except Exception:
        return ""


def compare(http, v):
    """Only decode new clips that have a near-identical cover and duration."""
    if not (v.get("frame") and v.get("src") and trends.duration(v["duration"])):
        return
    with db.conn() as c:
        if c.execute("SELECT 1 FROM clips WHERE fingerprint=?", (v.get("fingerprint"),)).fetchone():
            return
        rows = c.execute("""SELECT post,frame,src,sequence FROM clips WHERE seconds BETWEEN ? AND ?
                            AND frame IS NOT NULL AND src!='' AND post!=? ORDER BY published DESC""",
                         (trends.duration(v["duration"])-1,trends.duration(v["duration"])+1,v["post"]))
        nearby = [dict(r) for r in rows if (int(r["frame"],16)^int(v["frame"],16)).bit_count() <= 22][:2]
    if not nearby:
        return
    v["sequence"] = sequence(http,v["src"])
    if not v["sequence"]:
        return
    for row in nearby:
        if row["sequence"] is None:
            row["sequence"] = sequence(http,row["src"])
            with db.conn() as c:
                c.execute("UPDATE clips SET sequence=? WHERE post=?", (row["sequence"],row["post"]))
        if matches(v["sequence"],row["sequence"]):
            v["matched"] = row["post"]
            return
