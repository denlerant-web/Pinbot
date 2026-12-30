"""The private launch link unlocks a data-only batch of titles and descriptions."""

import base64
import json
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def open_series(token):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token):
        return None
    data = base64.b64decode(PACK)
    key = base64.urlsafe_b64decode(token + "=")
    try:
        pairs = json.loads(AESGCM(key).decrypt(data[:12], data[12:], b"jarvis:shorts:v1"))
    except (InvalidTag, ValueError):
        return None
    if len(pairs) != 10 or any(
        not title or len(title) > 100 or not body or len(body.encode()) > 5000 for title, body in pairs
    ):
        return None
    return pairs


PACK = b"""
KFnY3Gc8EhxvqIO+V3DpGbud/v/sa+m+51qTjcbP18ByZXwyIi3dO88k48tzG8+MG7qNSyRXxW+4
1kLNJ/GgXSn/xselr4sTMmxQXj9u5ydc1cdaWJZRT+Z5zxQEP8ED3tqhJ7fxukInQQneFnCjZoQI
KX8YlrlWaFoYRHwizAhDFYUFiXiu5zOzixZtiaAYEWCf4FK+3h49wRhnbNp86Se09D0/Luk8DfpW
eKtOANKFEITrqYXHV1B8wKqOCqdLzuXYS0jUhnIiljfk6McFEYhtlNP+q1i5Lkw6KaNGgAcwBzNU
NJwBVVqz7/UtBGGMPLv/kI1KsMDNkG/2uiOzwLNVCPp4fQMz7wK3kvCkePkIUk/EYN0+dzECVu6T
96yds3UPi7EnhDS1ZAHgJikrf4gQkDTGP3P1ExUlXkmDTcj6T9xjoXAI9lsKN6X/2Gz39fOD/J0T
rEhHYH/k/eG7tL/G1NhXTyTVAcvPkf62OVw29/j9jbCR789/FC5SakqgcqElAKL7kwNTvlIVjVO3
uNJS9U9UAlqw2OjcURaVZkvyg3hB310gn9BTH4QM0o+CwjRdRKOZZNpt5d73pfYcTplNFd+Oaea/
2pJT8194rB5XTM2GvRoD3XI+ekeC3GYgokm8P0tYbpaNIPgewF3rWHqsoveMX6/xBLKeyMHqwaXs
EUJJy+eFW6tJsS9t+guIdGPfP/o4nDdnreLRP9JojCv3gRbduacBVViuUQpTt/4/bQGp6nUIyMsn
BXFeSrmTlkducgIM6EfC92ULZEKfQY32c3nIsB+er8zPnro144Ub1cteefg20SWrKMzWlc9+SODt
acj0bSqrz/58ka+Clhv2TIgjmlz6PMivQMBU+WG0vXssEJz/Pqlxjsc+CS7ugznLFKCK6gPfXyxh
tnRXsXkJGcxX5E61/aqIIhlgRsF5O0KxnHV92TZ0S9OdEgI7pWsExMiVPsQq2+vRXNCeLsjqobfG
9jPBlG/BSsPXyhk0Kzyb/fJ0805vZFE4SUCkJVJDwnZHscneYaYic/D3NJoMA2qed954cljhMJr9
RezzY1fuSiYRIoecDYxDwVh+9PPbIOTxFUz3niTVm/Wy8rSSC84ZQuMUsuN1LTr6BphWvZxRbYBj
pdnoPnTEXZq7r9lCNvOGBs/xrlNagk0X3uqUEotw/GCA4IkSxcsEIX4M5S0V8kW5c2z783au+2S6
shFFtuSCEUXGyrfzAE0PiOX4EGz/VlnG/MEpD3n7cBpU2hEmmkzBUsDGGx26T6UTAVqDaAIeGaFs
2rDDedd81Ly/HTr/0GDCsdYCVzoZbXsEhjT8lxz0hKljtO4KXJIOraPGiT/HX0pkOOOmWdXoqVAd
fBOx/N06sqYTbgSDijPF0qhzcdfy+Q1kicZ+WqDxE2kiIJSu7Y/43VWWyTndPJ4orJg9ChCbM6Rj
BQWu2gQmKTx6Rsyik0VUltPPOiIEhuxdXh1btcXVG2HB3rFP/p1xRr36MiYvjsDaIwMulxvrN2I2
ec36KArluzBgBV3IPpDEFlH12iAVEoyazUsEV02sxPKLjl25n1W5XsbNSfetKSOM2KbsWVLRmtxp
wfZlW1PkBGb8JgSD9YpyW0a3x3x+JMZkE3mUZw5t4ntPfhoI4QS8A67OqNAPTb3EyGim1lzhyiEB
q+gnP24KQ8ds3WSi2ROp8hv+pDR9EP8S/Y/1NIJzidvgu2Ua+NRQc/HyG0ia+kxORyeDmmv6ErY5
FNEK9vAY9tJ8FzuPfOBYm2puv6rVU4AzAiCWPWJ8u3Wl40iVZPgDYrSA887VReSfIZm+LW3ojNLv
KF/zVw0KgIpFc83NVrtt/uS5jc3IcsaAW894bbohZimCICR1njhVrzL4TR8R9YTsvlzVPGkWoP2t
bu36iGexYN+oFTRA/3w71lU0xnrLxEBSzBWn1CwwqIUzv6jsF0m0Sj894J1+RSC1igFttT19PoIH
YG25MFwias+8I39ocHGNHz2yXXH27EoW32TA45GzKn3x3gFWdY2G0yvLEzfPXSfvwU/+wG+4HtMJ
dAIjyEm34IGiQCAOC70QxVOWS3YM3igAsXmGtzggXNFJgn15jvY0rjmZSqaOvokRnKHiddS7UCX4
gEE078vrs/ctPzcLcD4QEiQi0f6C5m4rTkngFOD3UjHlH1hCF+GUvsY5Bw3P6swkhn7tQJGM7UXA
tVp0prmEb13UUYPVUKr+mCr7KAtoivVvmD19E5oKHPwxEWCNBInSElgyxs9EUsp6F9xMrvHXB6FZ
/mlEXa/Xh5TstT+N8/VbTelgtZQGEVi7UgOJIntYr+a+LQTBw6qMU0qacTqNT40OZcL5Jy0QjcyP
w44tfmZ0CyYmbn079dy1n/xeLXR5IsfjUPnXt9bBNnncjSKDTXz/0sYZSZXcjYLOHIDb3tqQ1zia
jJHAjX/75uyqlK3mzLms/B/b+7N/xN5A/S28uoLoTZmZL17TLtsIvmA5x6Ww+V50laN3q/xG2nyx
qQRtcNhuIAdJPjXN3G1wVda4Dev++4Z8s/stZlqjUC1MwuZn5IfJJvF0D8Wg6yEx3IC9+M/LS5D8
ofsGuc8xNdTmAS+u3R71h+BWXaTq6osxIq7+D1nUeENvJL/RGacrZ6L0am76JoHDZpfDUvU3kPWu
jdGdfOZ6jcD+vQnNVk1sMBO3GewfSQQ/saCEVdHotbmYlmwVK4qyjVz18VPi+hYZlaUwyMOd9hZX
tC1JNg1Nhfn/uSzzG+urzROdrZNilB7ahOUGqHgiIppqdmI9Me6bHxshMgomuNLIRfS3goq7HcRS
1Mk7/LIXcnMwJOdm15jfZ6uJGylqPjT/h+uReHKI7C8HXDd/R1/Kdq748bu30Os0uA/qaSR/5tlU
QxZkuc2Yzk2SD+NnKiYX8AxtlqsZd284D5/Lr6OyKxhghqSVHwDmUAkKw5jVvybjCGXK6/5BTv15
HnkA3PgaQPo51EiXVKwzzZ85myfUF6dRW4/XY667BHSwnaHOV0ym7gAeONkoADAi2u/eVrgWQcW6
qRVnV+Pgq1di31xch+cfOMgMYvSBVU4UBiK08KTyVvThGYCpvTnsooF8nB2ERxxnty616snr8wMM
05eaxbDbRff/Dm6Zh2o8ptnh
"""
