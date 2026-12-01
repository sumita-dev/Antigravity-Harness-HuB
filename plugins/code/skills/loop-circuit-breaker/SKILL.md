---
name: loop-circuit-breaker
description: "Cơ chế ngắt mạch tự động chống lặp vô hạn, chống cháy token và kẹt tiến độ."
user_invocable: false
---
# Loop Circuit Breaker & Safety Protocol

Skill này cung cấp các thuật toán bảo vệ cơ học dành riêng cho **Controller / Orchestrator (Agent Điều Phối)** trong suốt quá trình điều phối Subagent.

---

## 1. Cơ Chế Ngắt Mạch (Circuit Breakers — Đồng bộ Triad `2/2/3`)

### A. Quy tắc Chống Kẹt Lỗi (Stagnation Breaker — Ngưỡng Triad `critic_rounds <= 2`, `qa_rounds <= 2`)
- **Định nghĩa:** Khi tác tử thực thi (`Builder` hoặc `Creator`) thực hiện sửa đổi nhưng tiếp tục gặp lỗi hoặc bị `Code_Critic` / `QA_Auditor` / `Compliance_Critic` từ chối lặp lại chạm trần Triad (`critic_rounds == 2` hoặc `qa_rounds == 2`, tối đa `total_cycles == 3`).
- **Hành động bắt buộc:**
  1. **TRIP CIRCUIT BREAKER (NGẮT MẠCH NGAY LẬP TỨC):** Nghiêm cấm dispatch vòng sửa vượt trần Triad (`critic_rounds > 2`, `qa_rounds > 2`, hoặc `total_cycles > 3`).
  2. **Cắt tỉa lỗi (Pruning):** Trích xuất tối đa 8 dòng quan trọng nhất của lỗi (bỏ các dòng log thừa và stack trace lặp).
  3. **Escalate (Báo cáo Sếp):** Trả verdict token `ESCALATE` và chuyển trạng thái phiên sang `ESCALATED` (khớp `harness/triad_protocol.py` & `harness/app_workflow.py`), báo cáo Sếp kèm phân tích nguyên nhân gốc rễ (Root Cause) và phương án xử lý để Sếp quyết định.

### B. Quy tắc Bế Tắc Tiến Độ (No-Progress Breaker — Trần `total_cycles <= 3`)
- Sau tối đa `total_cycles == 3` chu kỳ sửa đổi mà số lượng test pass không tăng lên hoặc phát sinh hồi quy mới -> Ngắt mạch ngay (`VERDICT: ESCALATE` / trạng thái `ESCALATED`), đánh giá lại kiến trúc với `Architect` thay vì tiếp tục code vá víu.

### C. Quy tắc Cầu Dao Thời Gian Nền & Dead-man's Switch Watchdog (Execution Time Breaker)

#### Scaffolding Script Kiểm Định AST Vòng Lặp & Đệ Quy (Dune Invariant)
Phân tích tĩnh AST phát hiện `while True` thiếu break/timeout và đệ quy thiếu base case:
```bash
python plugins/code/skills/loop-circuit-breaker/scripts/check_loop_thresholds.py [files...]
```
Script kiểm định: [check_loop_thresholds.py](./scripts/check_loop_thresholds.py).
- **Phạm vi áp dụng & Định nghĩa:** Khi một lệnh CLI terminal chuyển thành tiến trình chạy ngầm (`task-...` qua `run_command`), Quản đốc rơi vào trạng thái chờ Reactive Wakeup. Nếu tiến trình con bị deadlock hoặc treo hộp thoại ngầm (như Word/Excel COM, crawler, compile vô hạn), runtime có thể không tự kết thúc.
- **Quy định kích hoạt Dead-man's Switch (`schedule`):**
  - **CHỈ áp dụng cho lệnh CLI `run_command`:** Dead-man's Switch (`schedule`) **CHỈ** được kích hoạt khi đẩy lệnh CLI terminal chạy ngầm có nguy cơ dài hạn qua `run_command` (`45s` cho Fast-Tier, `240s` cho Full-Tier / Pytest toàn diện / Batch nặng).
  - **TUYỆT ĐỐI CẤM gọi `schedule` khi invoke SubAgent (`invoke_subagent`):** SubAgent đã có sẵn cơ chế Reactive Wakeup tự động của Antigravity (runtime tự động đánh thức Quản đốc ngay khi subagent hoàn tất turn hoặc gửi tin nhắn qua `send_message`). Việc đặt thêm timer `schedule` cho subagent là vi phạm quy chuẩn và gây lãng phí turn / wakeup giả.
- **Hành động bắt buộc (Dead-man's Switch Watchdog cho CLI Background Task):**
  1. **Kích hoạt chuông đánh thức dự phòng:** Tác tử gọi công cụ `schedule(DurationSeconds=240)` (hoặc `45s` cho task nhanh) kèm Prompt rõ ràng: `"[DEAD-MAN SWITCH] Kiểm tra tiến độ background task <task_id>. Nếu chưa xong hoặc kẹt thì ngắt mạch."`.
  2. **Xử lý khi được đánh thức:** Khi timer kích hoạt và đánh thức Quản đốc:
     - Gọi `manage_task(Action="list")` kiểm tra trạng thái task.
     - Nếu task vẫn `RUNNING` mà không có tiến độ mới hoặc chạm ngưỡng timeout: Lập tức gọi `manage_task(Action="kill", TaskId=...)`.
     - Quét và diệt triệt để tiến trình con treo: `taskkill /F /IM WINWORD.EXE` hoặc `Stop-Process -Name "WINWORD", "EXCEL" -Force`.
     - Kích hoạt trạng thái `TRIP CIRCUIT BREAKER (ESCALATED)`, báo cáo bằng chứng và nguyên nhân ngắt mạch ngay cho Sếp thay vì để tiến trình treo âm thầm.

---

## 2. Chuẩn Hóa Báo Cáo Kiểm Định Độc Lập (Adversarial Verifier)

Khi Controller gọi `Code_Critic`, `Compliance_Critic` (`TypeName="research"`, `Model="inherit"`) hoặc `QA_Auditor` (`Model="flash"`), kết quả trả về bắt buộc phải tuân theo mẫu đóng:

```markdown
## VERDICT: APPROVE | REJECT | ESCALATE

### 1. Test Evidence (Bằng chứng thực thi)
- Test Command: `npm test` / `pytest` (hoặc lệnh tương ứng của project)
- Kết quả: X passed, Y failed (BẮT BUỘC có snippet output thực tế)

### 2. Scope Audit (Phạm vi ảnh hưởng)
- Files Changed: N files (So sánh với yêu cầu spec ban đầu)
- Denylist Check: PASS (Không sửa đổi file nhạy cảm .env, auth, secrets)

### 3. Anti-Cheating Check (Chống gian lận test)
- Phát hiện test bị skip/disable/mock giả tạo: KHÔNG (PASS)

### 4. Lý do (Nếu REJECT / ESCALATE)
- Nêu rõ các điểm chưa đạt và gợi ý sửa đổi cụ thể cho `Builder` / `Creator`.
```

**Nguyên tắc vàng của Verifier:**
* Luôn giữ lập trường **REJECT** cho đến khi có bằng chứng thực nghiệm rõ ràng.
* Không tin vào lời khẳng định "Code đã chạy tốt" của `Builder` nếu thiếu log kết quả test thật.

---

## 3. Quản Lý Trạng Thái Bền Vững (`.brain/` hoặc `<artifact_dir>/scratch/`)

Mỗi khi một Task hoặc Milestone được nghiệm thu `APPROVE`:
1. Controller ghi nhận trạng thái vào vùng exempt `.brain/state.md` (hoặc `<artifact_dir>/scratch/state.md` trong thư mục brain Antigravity, khớp `is_exempt_orchestrator_path`; KHÔNG ghi `STATE.md` hay tạo thư mục scratch tại root dự án để tránh làm bẩn working tree và tránh vi phạm Check 1 Stop Hook).
2. Ghi nhận rõ: Task đã xong, commit liên quan, kết quả test hiện tại.
3. Giúp Sếp hoặc bất kỳ session nào sau này mở lên đều nắm được bức tranh tổng thể chỉ trong 1 giây mà không tốn token nạp lại toàn bộ lịch sử chat.
