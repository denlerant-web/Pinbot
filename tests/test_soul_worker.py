"""Exercise the actual SOUL socket with synthetic CLI events. No network or account."""
import os
from pathlib import Path
import shutil
import subprocess
import time
import pytest
from pinbot import soul_video as s


@pytest.mark.skipif(not shutil.which("node"),reason="requires Node")
def test_worker_classifies_and_uses_verified_result(tmp_path,monkeypatch):
    path=tmp_path/"codex"
    path.write_text("""#!/usr/bin/env python3
import sys,json
if sys.argv[1:] == ['login','status']:sys.exit(0)
assert '--json' in sys.argv and sys.argv.index('-')<sys.argv.index('-i')
job=json.loads(sys.stdin.read().splitlines()[-1])
if job['caption']=='success':
    answer=dict(prompt_en='Use @Image1.',observation_ru='Фон',question_ru='',sources_ru='Фото')
    print(json.dumps(dict(type='item.completed',item=dict(type='agent_message',text=json.dumps(answer)))))
    sys.exit(0)
print(json.dumps(dict(type='turn.failed',error={'message':job['caption']+' private content'})))
sys.exit(1)
""")
    path.chmod(0o700)
    sock=str(tmp_path/"s")
    monkeypatch.setattr(s,"SOCKET",sock)
    env={'PATH':str(tmp_path)+':'+os.environ['PATH'],'SOUL_SOCKET':sock}
    worker=subprocess.Popen(['node',str(Path(__file__).parents[1]/"soul/worker.mjs")],env=env)
    try:
        for i in range(100):
            if Path(sock).exists():break
            time.sleep(.04)
        job=dict(seconds=1,sheets=['/9j/'],speech='',mode='photo',model='SOUL')
        for caption,error in [
            ('usage limit reached','codex_limit'), ('403 Forbidden','codex_access'),
            ('401 Unauthorized','codex_auth'), ('stream disconnected','codex_network'),
            ('unexpected argument','codex_config'),('unknown','codex')]:
            with pytest.raises(s.Problem) as failure:
                s.rpc(dict(job,caption=caption),6)
            assert str(failure.value)==error
        answer=s.rpc(dict(job,caption="success"),6)
        assert answer["prompt_en"]=="Use @Image1."
    finally:
        worker.terminate()
        worker.wait(timeout=4)

