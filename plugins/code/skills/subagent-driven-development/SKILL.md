---
name: subagent-driven-development
description: Chia kế hoạch đã chốt thành task độc lập giao từng subagent kèm review và Progress Ledger. Lập đặc tả trước khi chia task dùng sdd-spec-kit.
---

# Phát Triển Theo Tác Tử Con (Subagent-Driven Development - SDD)

## Tổng Quan (Overview)

Thực thi kế hoạch kiến trúc bằng cách bẻ nhỏ công việc thành các nhiệm vụ độc lập (independent tasks). Mỗi nhiệm vụ được bàn giao cho một tác tử con (subagent implementer) sở hữu ngữ cảnh cô lập (fresh context), tiếp nối bằng một vòng review độc lập và ghi nhận tiến độ liên tục vào Progress Ledger.

**Nguyên tắc cốt lõi:**
- Fresh subagent trên từng task: Không làm ô nhiễm ngữ cảnh (context pollution).
- Kiểm soát tiến độ qua sổ cái (Progress Ledger): Phục hồi hoàn hảo sau context compaction.
- Vòng lặp sửa lỗi có kiểm soát (Fix-Loop cap): Ngưỡng mặc định Triad là `critic_rounds <= 2`, `qa_rounds <= 2`, `total_cycles <= 3` (theo `GEMINI.md`); chỉ nâng tối đa 5 vòng khi chạy chế độ SDD tách task phức tạp có nâng cấp model (model escalation).
- Đánh giá toàn nhánh ở cuối chu trình (Whole-branch final review).

## Cơ Chế Sổ Cái Tiến Độ (Progress Ledger)

Ngữ cảnh hội thoại của AI có thể bị nén (compaction) hoặc mất dấu khi tác vụ kéo dài. Do đó, toàn bộ trạng thái thực thi SDD phải được lưu bền vững vào file sổ cái:

- Đường dẫn file: `.harness/sdd/progress.md` (hoặc thư mục workspace riêng biệt của kế hoạch).
- Dòng định danh đầu tiên: `# SDD Ledger — plan: <đường dẫn plan>`
- Định dạng ghi nhận:
  + Bắt đầu task: `Task <N>: started (<mô tả ngắn>)`
  + Vòng sửa lỗi: `Task <N>: fix round <R>/5 (<X> addressed, <Y> open; commits <base>..<head>)`
  + Hoàn thành task: `Task <N>: complete (commits <base>..<head>, review clean)`
  + Phán quyết hoãn/park: `Task <N>: parked — <vấn đề> — Ruling: <lý do chấp nhận>`

Khi khôi phục phiên sau compaction: Đọc trực tiếp sổ cái `progress.md` và `git log` để xác định task tiếp theo cần chạy, tuyệt đối không re-dispatch lại các task đã có trạng thái `complete`.

## Quy Trình Vận Hành Từng Task (The Task Loop)

1. **Bẻ nhỏ & Đóng gói Task Brief (Chuẩn hóa Prefix Caching):**
   - Trích xuất yêu cầu cụ thể, giá trị hằng số, chữ ký hàm và ca kiểm thử cho từng task.
   - Giao việc cho Implementer kèm đường dẫn brief và file báo cáo (report path).
   - Implementer không tự ý spawn subagent khác.
   - **Cấu trúc Prompt Dispatch chuẩn Prefix Caching:** Khi gọi `invoke_subagent`, sắp xếp prompt theo 3 tầng để tối đa hóa tỷ lệ Cache Hit (tiết kiệm 50%–90% token đọc):
     + *Prefix Cố Định (Đầu):* Role định danh + Ràng buộc quy chuẩn + Định nghĩa hoàn thành (DoD).
     + *Context Tĩnh (Giữa):* Specification trích lục, API Contracts, Constants.
     + *Suffix Biến Đổi (Cuối):* Task Brief cụ thể, mã code diff hiện tại, log lỗi bài test, tham số runtime.

2. **Thực thi & Tự kiểm thử (Implementation & Self-Testing):**
   - Implementer viết mã nguồn, viết test tương ứng, chạy test chứng minh xanh và commit.
   - Trả về báo cáo gồm: trạng thái (`DONE` hoặc `DONE_WITH_CONCERNS`), commit hash và kết quả test.

3. **Thẩm định nhiệm vụ (Task-Scoped Review):**
   - Khởi chạy Reviewer độc lập thẩm định 2 chiều bắt buộc: Tuân thủ Spec (Spec Compliance) VÀ Chất lượng mã nguồn (Task Quality).
   - Reviewer đối soát trực tiếp diff commit với brief và các ràng buộc toàn cục.

4. **Vòng lặp sửa lỗi (Fix-Loop — mặc định Triad `critic<=2, qa<=2, total<=3`; SDD phức tạp tối đa 5 vòng):**
   - Nếu phát hiện lỗi Spec ❌ hoặc lỗi nghiêm trọng (Critical/Important), kích hoạt vòng lặp sửa lỗi.
   - **Vòng 1 - 3:** Tiếp tục giao cho implementer ban đầu sửa (tận dụng ngữ cảnh đã hiểu rõ code).
   - **Vòng 4 - 5 (Model Escalation):** Nếu sau 3 vòng vẫn chưa giải quyết dứt điểm, khởi chạy Implementer mới với model mạnh hơn một bậc (ví dụ nâng từ Flash lên Pro) để phá vỡ bế tắc tư duy.
   - Mỗi vòng sửa đều chạy re-review kiểm chứng.
   - Nếu chạm mốc vòng 5 mà vẫn còn điểm chưa giải quyết: Trọng tài (Quản đốc/Architect) phân xử (adjudicate), ghi rõ `Ruling:` vào sổ cái và chỉ dừng lại nếu toàn bộ các hướng tiếp theo đều là phỏng đoán.

5. **Nghiệm Thu Toàn Nhánh (Whole-Branch Final Review):**
   - Khi tất cả các task đã `complete`, kích hoạt đợt review toàn diện trên toàn bộ nhánh so với base branch bằng model mạnh nhất.
   - Nếu có phát hiện lỗi, gom thành MỘT đợt sửa duy nhất (single fix wave) để tối ưu chi phí.

## Kỷ Luật Worktree & Disk I/O Đa Tác Tử (Multi-Agent Worktree & Disk I/O Hygiene)

Khi khởi tạo nhiều worktree hoặc điều phối subagent song song:
- **Tắt `gc.auto` trên worktree:** Luôn đặt `git config gc.auto 0` (hoặc tạo bằng `git -c gc.auto=0 worktree add ...`) để ngăn các tiến trình Git chạy nén đối tượng nền đồng thời gây nghẽn SSD.
- **Dùng chung package store (read-mostly):** Giữ nguyên `GOMODCACHE` và `pnpm` store / `npm` cache dùng chung thay vì nhân bản cache cho từng worktree.
- **Bọc lệnh nặng qua Host Gate:** Mọi bước `install`, `worktree`, `build`, `test` nặng chạy qua `scripts/host_gate.py` (giới hạn pool `io_heavy=1`, `compute_io=2` và hạ mức ưu tiên Disk I/O).
