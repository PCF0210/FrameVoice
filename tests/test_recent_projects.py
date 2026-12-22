from __future__ import annotations

from framevoice.common.recent_projects import RecentProjectStore


def test_recent_projects_persist_order_update_and_remove(work_tmp):
    path = work_tmp / "recent_projects.json"
    store = RecentProjectStore(path, max_items=3)
    assert store.list() == []
    store.add(name="a.mp4", media_path="a.mp4", srt_path="a.srt", txt_path="a.txt", cue_count=1, mode="manual")
    store.add(name="b.mp4", media_path="b.mp4", srt_path="b.srt", cue_count=2, mode="recognition")
    assert [p.name for p in store.list()] == ["b.mp4", "a.mp4"]
    # 重新添加同一 srt 会更新并移到最前，不产生重复
    store.add(name="a.mp4", media_path="a.mp4", srt_path="a.srt", cue_count=5, mode="manual")
    items = store.list()
    assert [p.name for p in items] == ["a.mp4", "b.mp4"] and items[0].cue_count == 5
    assert items[0].updated_at
    # 重新加载持久化数据
    assert [p.name for p in RecentProjectStore(path).list()] == ["a.mp4", "b.mp4"]
    store.remove("a.srt")
    assert [p.name for p in store.list()] == ["b.mp4"]
    # 容量限制
    for i in range(5):
        store.add(name=f"v{i}.mp4", media_path=f"v{i}.mp4", srt_path=f"v{i}.srt")
    assert len(store.list()) == 3
    path.write_text("{broken", encoding="utf-8")
    assert store.list() == []
