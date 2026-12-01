# Native Readiness

Antigravity E2E: **OBSERVED** (đã xác minh live E2E trọn vòng cho cả `workflows/app_triad.py` và `workflows/marketing_triad.py` trên Antigravity 2.0 tại commit `5bd736a`, bổ sung cùng 4 năng lực lõi đã `OBSERVED` từ đợt smoke 2026-11-15). Chính sách vận hành hiện hành áp dụng **30-Day Feature Freeze** cho lớp Hook/Regex (chỉ chấp nhận bugfix hoặc cắt false-positive, không thêm hook hay regex chặn mới). Repo tests và CLI execution chỉ chứng minh checkpoint/CLI/tool behavior cục bộ.

| State | Nghĩa |
| --- | --- |
| OBSERVED | Đã gọi thành công capability thật trong runtime đích; có timestamp/input/result/evidence |
| DECLARED | Metadata/config/prompt nêu capability, chưa quan sát hoạt động |
| UNAVAILABLE | Inventory/runtime báo không có capability cần dùng |
| NOT_VERIFIED | Chưa kiểm hoặc chưa đủ bằng chứng, không tự suy thành PASS |

## Capability inventory (đồng bộ theo smoke 2026-11-15)

| Capability | Trạng thái hiện tại | Evidence đã quan sát / cần bổ sung |
| --- | --- | --- |
| Native subagent dispatch | OBSERVED (2026-11-15) | Đã gọi thực tế `invoke_subagent` (`research`, `self`, `browser`), `manage_subagents`, `send_message` |
| Independent context/actor | OBSERVED (2026-11-15; Live E2E commit `5bd736a`) | Runtime tạo conversationId tách biệt cho từng SubAgent; E2E trọn vòng app/marketing đã xác minh `OBSERVED` tại commit `5bd736a` |
| File read/artifact write/source write | OBSERVED (2026-11-15) | `TypeName="research"` vô hiệu hóa native write tools; `TypeName="self"` giữ quyền ghi |
| Terminal/process | OBSERVED (2026-11-15) | Command/cwd/exit/log thật, tách biệt khỏi quyền file-write |
| Browser local preview | OBSERVED (2026-11-15) | Xác minh `http://127.0.0.1:18923/index.html`, click DOM + `BROWSER_HOST_FACTS` + screenshot; `file://` bị chặn |
| Branch/worktree checkout | OBSERVED (2026-11-15) | `Workspace="share"` tạo git worktree cô lập (`subagent-Builder-...`), giữ workspace gốc sạch |
| MCP/search/platform access | DECLARED | Inventory/connectivity/source evidence, ghi missing quota/token/coverage |
| Config model tiers | DECLARED | Lựa chọn chuẩn Antigravity 2.0 (`inherit`, `pro`, `flash`, `flash_lite`) trong `configs/harness_config.json` |
| Sandbox enforcement | OBSERVED (2026-11-15) | Đã xác nhận read-only sandbox cho `TypeName="research"` và worktree cô lập cho `Workspace="share"` |
| Native app/marketing E2E | OBSERVED (commit `5bd736a`) | `workflows/app_triad.py`: `final_status: APPROVED`, worktree `workflow-self-5f555fa5`, commit `4c5b519f`, 12/12 passed; `workflows/marketing_triad.py`: `final_status: APPROVED`, 4 HTTP 200 claims từ `docs.pytest.org`, Compliance Critic (`research`) verify độc lập 4/4 PASS |

Không gộp tool access và write_tools: terminal/MCP/browser có schema/quyền riêng. OBSERVED ở Codex không tự chuyển capability Antigravity thành OBSERVED.

## Recipes thực dụng

Portable package (fresh target, không sửa global profile/session):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File setup/setup.ps1 -TargetDirectory .brain/portable-smoke -SkipSessionRestore
py -3.12 .brain/portable-smoke/run_harness.py --help
py -3.12 -m pytest tests/test_setup.py tests/test_native_contracts.py -q --basetemp .brain/native-contract-smoke -p no:cacheprovider
```

Setup merges defaults vào config hiện có, giữ user choices; target không là repo/ancestor và không có symlink/junction ancestors/cleanup children. Không dùng default global install để test. Global khi chủ động chọn: `powershell -NoProfile -ExecutionPolicy Bypass -File setup/setup.ps1 -SkipSessionRestore`, default user profile .gemini/config; dependencies cần interpreter phù hợp. Copy run_harness.py/docs/runtime/tests hỗ trợ Stop hook smoke. Packaged Git-tracking test vẫn cần Git checkout, không tạo .git giả trong portable archive.

App: dùng prompt/CLI/payload trong `docs/app-workflow-guide.md`, Reviewer độc lập và Sếp duyệt đúng Spec, Builder/QA cùng current checkout, test/build/browser evidence mỗi applicable AC. CLI/backend không cần browser AC, vẫn cần PASS evidence. Optional Task Board profile chỉ với brief đó.

Marketing: dùng `docs/marketing-workflow-guide.md` content và research-only; Critic kiểm sources/claim coverage/hashes/required checks. Publishing preparation local không gửi; smoke không real publish/paid API/deploy. Mocked Facebook failures và malicious dashboard browser fixtures không thay native research E2E.

Ghi actual invocation/schema/actor/context/checkout/tool status/commands/exit/evidence/AC result/reject counters. Không ghi native-complete khi capability thiếu; không sử dụng URL, log template hoặc actor ID tự khai báo làm authenticated evidence.

## Maintenance scope

Cổng human Spec là behavior sản phẩm native Antigravity khi tạo app; không tự áp vào việc Codex sửa/audit harness đã được Sếp giao. Planning checkpoint harness-completion cũ được giữ nguyên trong `.brain/artifacts/harness-completion/maintenance-checkpoint-archive.json`, không còn product job active, không ghi signoff/APPROVED giả. Canonical design/spec/review artifacts vẫn giữ để đối chiếu, không sửa approval hashes hồi tố.

Runtime .brain/ hoàn toàn gitignored; integrity scanning source bỏ generated .brain fixtures, trong khi Git-tracking integrity tests vẫn kiểm runtime tracking và .env.example. Archive không có .git phải báo test_env_example_duoc_commit không chứng minh tracked state; không bỏ/skip test hay claim Git verification pass.


## Local execution receipts (schema 3 app)

App checkpoint schema 3 giữ receipts do local runner tạo cho argv/cwd/exit/output hashes và current manifest; marketing giữ schema 1. Tests của receipt store chỉ quan sát hành vi local, không chứng minh native dispatch, actor identity, model availability hoặc browser. Model policy export resolve config tier và vẫn DECLARED. Native Antigravity E2E đã đạt `OBSERVED` qua phiên live workflow tại commit `5bd736a` (chi tiết ở cuối tài liệu).

Dùng CLI schema 3 theo `docs/app-workflow-guide.md`; không tái dùng payload report schema 2 để claim runner verification. Chi tiết optional requirement/task/AC/verification mapping, dependency APPROVED, bounded skill composition và Chief-only decomposition ở `docs/upgrade-policy.md`.

## Maintenance smoke status (2026-10-22)

Portable installer checks ran against isolated temporary targets, including first install, repeat install, preserved user config/files, fail-closed plugin conflict, and a simulated mid-commit failure with rollback. Skill integrity lint and targeted router tests also ran locally. These results do not exercise Antigravity dispatch or UI. The native smoke remains `NOT_VERIFIED`; this session has no Antigravity 2.0 UI/runtime surface available. See `reports/native-smoke-2026-10-22.md` for the local receipts and the blocked native steps.

## Native Antigravity 2.0 Smoke Status (2026-11-15)

- **Native subagent dispatch (`invoke_subagent`, `manage_subagents`, `send_message`):** `OBSERVED` — Đã gọi thực tế `TypeName="research"` (`0da2144c-e003-4964-873e-8f89275974f3`), `TypeName="self"` (`f0eec653-4cd0-4936-93a8-29c1686834ea`), và `TypeName="browser"` (`f645db45-08e3-4ca0-8ea9-15fd82bd0e58`).
- **Read-only Sandbox (`TypeName="research"`):** `OBSERVED` — Subagent `research` bị vô hiệu hóa hoàn toàn native write tools (`write_file`, `edit_file`), chỉ còn công cụ đọc/tìm kiếm.
- **Browser local preview (`TypeName="browser"`):** `OBSERVED` — Xác nhận `file://` bị chặn (`ERR_DISALLOWED_URL`), phục vụ qua HTTP `http://127.0.0.1:18923/index.html` thành công, xác minh click đổi trạng thái `STATUS: OK` -> `VERIFIED_BY_CLICK` (`BROWSER_HOST_FACTS` khớp `visited_origins: http://127.0.0.1:18923`, screenshot `final_step_12.png`, 0 console errors), và giữ `browser` idle không cần `kill_all`.
- **Branch/worktree checkout (`Workspace="share"`):** `OBSERVED` — Đã gọi `invoke_subagent` với `TypeName="self"`, `Workspace="share"` (`dfcf0c91-87cf-44fd-800c-e7b6e22c6347`) trên git repo `smoke-triad-app` (`44c719d [master]`). Runtime tự tạo git worktree cô lập tại `C:\Users\<user>\.gemini\antigravity\worktrees\d4efd1d9-2c3a-461b-bede-69e3c31a8f35\subagent-Builder-Share-Smoke-self-a7b52bb7` (nhánh `subagent-Builder-Share-Smoke-self-a7b52bb7`); subagent ghi `share-smoke.txt` (`?? share-smoke.txt` trong worktree) trong khi workspace gốc vẫn sạch (`git status --short` trống).

## Native Antigravity 2.0 Live E2E Status (commit `5bd736a`)

- **`workflows/app_triad.py`:** `OBSERVED` — Chạy trọn vòng native `run_workflow` trên Antigravity 2.0 đạt `final_status: APPROVED` trên worktree cô lập `workflow-self-5f555fa5`, commit `4c5b519f`, kiểm thử thực tế `12/12 passed`.
- **`workflows/marketing_triad.py`:** `OBSERVED` — Chạy trọn vòng native `run_workflow` trên Antigravity 2.0 đạt `final_status: APPROVED`, trích xuất 4 claim có bằng chứng `HTTP 200` thật từ `docs.pytest.org`, và `Compliance Critic` (`TypeName="research"`) đối soát độc lập đạt `4/4 PASS`.

## Chính Sách 30-Day Feature Freeze (Lớp Hook / Regex)

- **Phạm vi đóng băng:** Toàn bộ lớp Stop/PreInvocation/PostToolUse hooks (`scripts/enforce_*.py`, `scripts/unified_stop_pipeline.py`, `scripts/gate_*.py`, `harness/validators/hallucination_detector.py` regex rules).
- **Quy tắc trong 30 ngày kể từ mốc chốt Live E2E (`5bd736a`):**
  1. **KHÔNG thêm** hook mới, không bổ sung regex chặn mới hoặc tăng độ phức tạp điều phối.
  2. **CHỈ cho phép** vá lỗi (bugfix) đã quan sát thực tế, cắt giảm false-positive (như cụm tiếng Việt trung tính, lệnh thao tác `.brain/` / `~/.gemini/` hợp lệ), và tinh gọn/hợp nhất cơ chế đồng bộ SSOT.
  3. Mọi đề xuất mở rộng lớp guard chỉ được xem xét sau khi kết thúc chu kỳ 30 ngày ổn định vận hành kèm số liệu thực chứng.
