import json

import cv2
import numpy as np
import pytest

from tests.api.helpers import wait_for


@pytest.fixture
def clip(tmp_path):
    p = tmp_path / "clip.mp4"
    w = cv2.VideoWriter(str(p), cv2.VideoWriter_fourcc(*"mp4v"), 10, (320, 240))
    for i in range(40):
        img = np.full((240, 320, 3), 80, np.uint8)
        cv2.rectangle(img, (i * 5, 150), (i * 5 + 60, 200), (200, 200, 200), -1)
        w.write(img)
    w.release()
    return p.read_bytes()


ZONE = {"id": 0, "camera_id": 0, "kind": "yellow_1_10", "label": "Test zone",
        "polygon": [[60, 100], [260, 100], [260, 230], [60, 230]], "params": {}}


def test_job_lifecycle(api, clip):
    r = api.post("/api/testing/jobs", files={"video": ("clip.mp4", clip, "video/mp4")},
                 data={"modules": "yellow_line,parking", "speedup": "30"})
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]
    j = api.get(f"/api/testing/jobs/{job_id}").json()
    assert j["state"] == "uploaded" and j["width"] == 320 and j["height"] == 240
    anon = api.as_(None)
    ff = anon.get(f"/api/testing/jobs/{job_id}/first_frame.jpg?token={api.token}")
    assert ff.status_code == 200 and ff.content[:2] == b"\xff\xd8"
    assert anon.get(f"/api/testing/jobs/{job_id}/first_frame.jpg").status_code == 401

    z = api.put(f"/api/testing/jobs/{job_id}/zones", json=[ZONE]).json()
    assert z[0]["id"] == 1
    assert api.get(f"/api/testing/jobs/{job_id}").json()["state"] == "ready"
    assert api.get(f"/api/testing/jobs/{job_id}/annotated.mp4").status_code == 404

    assert api.post(f"/api/testing/jobs/{job_id}/start").status_code == 200
    done = wait_for(lambda: (x := api.get(f"/api/testing/jobs/{job_id}").json())["state"] in ("done", "error") and x,
                    timeout=60)
    assert done["state"] == "done", done
    assert done["progress"] == 1.0 and done["events_count"] >= 1

    events = api.get(f"/api/testing/jobs/{job_id}/events.json").json()
    assert events and events[0]["type"] == "zone_enter" and events[0]["zone_id"] == 1
    # scaled clock: video_t * speedup == ts - t0, so the events sit inside the clip
    assert 0 <= events[0]["video_t"] <= 4.0

    csv = anon.get(f"/api/testing/jobs/{job_id}/events.csv?token={api.token}&lang=en")
    assert csv.status_code == 200 and "Entered zone" in csv.content.decode("utf-8-sig")

    url = f"/api/testing/jobs/{job_id}/annotated.mp4?token={api.token}"
    full = anon.get(url)
    assert full.status_code == 200 and full.headers["content-type"] == "video/mp4"
    assert full.headers.get("accept-ranges") == "bytes"
    size = len(full.content)
    assert size > 1000 and b"ftyp" in full.content[:64]
    part = anon.get(url, headers={"Range": "bytes=100-299"})
    assert part.status_code == 206
    assert part.headers["content-range"] == f"bytes 100-299/{size}"
    assert part.content == full.content[100:300]
    cap = cv2.VideoCapture(str(api.ctx.data_dir / "jobs" / job_id / "annotated.mp4"))
    assert cap.isOpened() and int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) >= 30
    cap.release()

    # module tables of the test live in the job's own DB file
    assert (api.ctx.data_dir / "jobs" / job_id / "job.db").exists()
    assert api.get("/api/events").json()["total"] == 0


def test_job_with_zones_upfront_and_validation(api, clip):
    r = api.post("/api/testing/jobs", files={"video": ("clip.mp4", clip, "video/mp4")},
                 data={"modules": "yellow_line", "speedup": "5", "zones": json.dumps([ZONE])})
    job_id = r.json()["job_id"]
    assert api.get(f"/api/testing/jobs/{job_id}").json()["state"] == "ready"
    assert any(j["id"] == job_id for j in api.get("/api/testing/jobs").json())
    bad = api.post("/api/testing/jobs", files={"video": ("clip.mp4", b"not a video", "video/mp4")},
                   data={"modules": "yellow_line", "speedup": "5"})
    assert bad.status_code == 422
    assert api.post("/api/testing/jobs", files={"video": ("clip.mp4", clip, "video/mp4")},
                    data={"modules": "yellow_line", "speedup": "500"}).status_code == 422
    assert api.post("/api/testing/jobs", files={"video": ("clip.mp4", clip, "video/mp4")},
                    data={"modules": "speeding", "speedup": "5"}).status_code == 422
    assert api.get("/api/testing/jobs/nope").status_code == 404
    assert api.delete(f"/api/testing/jobs/{job_id}").status_code == 204
    assert not (api.ctx.data_dir / "jobs" / job_id).exists()


def test_job_progress_on_ws(api, clip):
    job_id = api.post("/api/testing/jobs", files={"video": ("clip.mp4", clip, "video/mp4")},
                      data={"modules": "yellow_line", "speedup": "10", "zones": json.dumps([ZONE])}).json()["job_id"]
    with api.c.websocket_connect(f"/ws?token={api.token}") as ws:
        api.post(f"/api/testing/jobs/{job_id}/start")
        states = []
        for _ in range(400):
            msg = ws.receive_json()
            if msg["type"] == "test_progress" and msg["data"]["job_id"] == job_id:
                states.append(msg["data"]["state"])
                if msg["data"]["state"] in ("done", "error"):
                    break
    assert states[0] == "processing" and states[-1] == "done"


def test_job_services_expose_the_clock_scale(tmp_path):
    from api.jobs import JobServices, _JobState
    from modules.common.runtime import clock_scale

    st = _JobState("j1", [], 30.0, 0.0, tmp_path, None)
    assert clock_scale(JobServices(None, st, "parking", None)) == 30.0
    assert clock_scale(object()) == 1.0
