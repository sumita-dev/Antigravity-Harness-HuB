# Agent Registry — Hợp đồng dispatch native

Bảng này là metadata và hợp đồng prompt, không phải schema API Antigravity. Quản đốc kiểm inventory thực tế rồi dùng công cụ subagent mà runtime cung cấp; không suy ra công cụ hoặc tham số từ ví dụ của repo. Exporter chỉ xuất prompt/frontmatter, không chạy agent.

| Agent | Branch | Stage | Role file | Quyền theo prompt |
| --- | --- | --- | --- | --- |
| `Architect` | app | DESIGN | agents/app/architect.md | Đọc source; ghi Spec/artifacts |
| `Design_Reviewer` | app | DESIGN_REVIEW | agents/app/design_reviewer.md | Đọc Spec/source; trả verdict/findings qua `[Message]`, không sửa file |
| `Apple_Design_Critic` | app | DESIGN_REVIEW | agents/app/apple_design_critic.md | Đọc ảnh PNG (`read_file`), DOM metadata; chấm điểm Apple HIG (`model: inherit`), không sửa file |
| `Builder` | app | IMPLEMENTATION | agents/app/builder.md | Sửa source/tests theo Spec đã duyệt |
| `Code_Critic` | app | CRITIQUE | agents/app/code_critic.md | Soi Spec GAP, boundary logic, dirty mocks, không sửa file |
| `QA_Auditor` | app | AUDIT | agents/app/qa_auditor.md | Đọc source; terminal test/browser; ghi evidence/report |
| `E2E_Engineer` | app | E2E | agents/app/e2e_engineer.md | Chạy/ghi kịch bản Playwright POM; chụp screenshots/traces |
| `E2E_Critic` | app | E2E_REVIEW | agents/app/e2e_critic.md | Đọc kịch bản/screenshots/traces; kiểm 100% AC, không sửa file |
| `Web_Researcher` | marketing | RESEARCH | agents/marketing/web_researcher.md | Đọc/search; ghi dossier/evidence |
| `Creator` | marketing | CREATION | agents/marketing/creator.md | Đọc dossier; ghi draft/artifacts |
| `Content_Critic` | marketing | CRITIQUE (tùy chọn / optional) | agents/marketing/content_critic.md | *(Optional — ngoài lõi Marketing Triad 3 vai)* Soi logic, angle, VoC; trả verdict qua `[Message]`, không sửa draft |
| `Compliance_Critic` | marketing | AUDIT | agents/marketing/compliance_critic.md | Đọc artifacts/dossier; trả verdict & 4-pillar findings qua `[Message]`, không sửa/ghi file |
| `Synthesizer` | cross | Sau task | agents/synthesizer.md | Chưng cất skill theo phạm vi được giao |

## Routing và ràng buộc

Luôn đọc checkpoint `stage`/`next_agent` trước keyword; keyword chỉ chọn skill khi chưa có workflow hoặc bổ sung chuyên môn. App: Architect → Design Reviewer độc lập → Sếp duyệt đúng Spec SHA256 → Builder → Code Critic độc lập → QA độc lập. Marketing Triad lõi (3 vai): `Web_Researcher` → `Creator` → `Compliance_Critic` (với `research-only`: `Web_Researcher` → `Compliance_Critic`; `Content_Critic` là vai trò mở rộng **tùy chọn / optional** ngoài lõi 3 vai, chỉ gọi thêm khi cần thẩm định riêng angle/VoC trước `Compliance_Critic`). APPROVED/ESCALATED không dispatch Maker mới tự động.

REJECT lần đầu quay Maker của pha; REJECT thứ hai trong cùng pha chuyển ESCALATED ngay. Counters design/code của app và audit marketing tồn tại qua restart/resubmit/revise; không tạo task ID mới để bỏ gate.

Builder và QA phải dùng cùng checkout chứa source/test/config hiện tại, gồm staged, unstaged, untracked. Bản `git diff main...HEAD` chỉ là dữ liệu phụ, không đủ làm snapshot hoặc handoff. Nếu runtime tạo branch/worktree riêng, ghi absolute checkout và bàn giao thư mục đó cho QA; kiểm manifest bytes hiện tại trước audit.

Architect khác Reviewer; Builder khác QA; Researcher/Creator khác Critic. Actor ID là provenance khai báo, không chứng thực identity hay context isolation. Runtime phải tạo context độc lập và quan sát isolation thực tế.

## Tools và sandbox

Frontmatter `enable_write_tools`, `enable_mcp_tools`, `workspace`, `model` là cấu hình khai báo. File-write, terminal execution và MCP/browser là các capability khác nhau; quyền ghi file không tự cấp quyền terminal. Cho phép ghi artifact không cho phép sửa source. Khi runtime không có sandbox theo đường dẫn, hạn chế này chỉ được nhắc bằng prompt và kiểm bằng diff/manifest, không được claim đã cưỡng chế.

**Chuẩn Sandbox Antigravity 2.0 bắt buộc khi gọi `invoke_subagent`:**
- Các vai trò chỉ đọc (`Design_Reviewer`, `Apple_Design_Critic`, `Code_Critic`, `E2E_Critic`, `Content_Critic`, `Compliance_Critic`) **bắt buộc** dùng `TypeName="research"` (read-only sandbox gốc) hoặc `define_subagent(EnableWriteTools=False)` với `Model="inherit"`; **cấm dùng `TypeName="self"`**.
- Vai trò `Builder` chạy với `Workspace="share"` để cô lập working copy trước khi QA kiểm tra.
- `TypeName="browser"` giữ trạng thái idle để tái sử dụng qua `send_message`, miễn `manage_subagents(Action="kill_all")`.

Kiểm từng capability theo trạng thái OBSERVED / DECLARED / UNAVAILABLE / NOT_VERIFIED trong `docs/native-readiness.md`. Thiếu browser không cho phép tự nhận UI PASS; QA hợp lệ có thể nộp PARTIAL_APPROVE và giữ AUDIT_PENDING_BROWSER theo hợp đồng app.

Model tiers trong `configs/harness_config.json` giữ lựa chọn hiện hữu; chưa có adapter resolve/gọi model và không đảm bảo model khả dụng.

Hướng dẫn payload: `docs/app-workflow-guide.md`, `docs/marketing-workflow-guide.md`. Product gates áp dụng job native Antigravity; bảo trì/audit chính harness đã được Sếp giao không cần tạo product task/signoff giả.
