---
name: forensics
description: Khảo cổ lỗi ngầm, runtime trace, race condition và hồi quy Git đa chặng bằng Agentic RAG; sau khi tìm gốc bàn giao systematic-debugging sửa lỗi.
---
# Skill: /forensics — Chẩn Đoán Lỗi Chuyên Sâu & Khảo Cổ Hồi Quy

Chẩn đoán chuyên sâu trước khi can thiệp vào mã nguồn nhằm tìm kiếm nguồn gốc lỗi ngầm, race condition và hồi quy mã nguồn bằng mô hình **Multi-Hop Forensics RAG**.

> **Ranh giới Hợp đồng & Phân định với Systematic Debugging / Why:**
> - `/forensics` chuyên trách: Khảo cổ học vết lỗi ngầm (Runtime memory leak, race condition, crash dump, flamegraph, git bisect regression). Forensics thu thập bằng chứng thực tế và bàn giao nguyên nhân gốc cho `/systematic-debugging` thực hiện chu trình sửa lỗi 4 pha.
> - Khác với `/why` (tập trung vào *lý do kiến trúc lịch sử* và *Chesterton's Fence*), `/forensics` tập trung thuần túy vào *truy tìm nguồn gốc phát sinh lỗi kỹ thuật*.

---

## Ba Nhánh Chẩn Đoán Cốt Lõi

```mermaid
flowchart TD
    Bug["Triệu chứng lỗi / Bug / Crash"] --> Triad{"Phân loại Chẩn đoán"}
    Triad -->|Hệ thống đang chạy| Runtime["1. Runtime Forensics<br/>(Live Instrumentation, Socket, Memory Leak)"]
    Triad -->|Có file dump / profile| Trace["2. Trace Forensics<br/>(Heap snapshot, CPU profile, Flamegraph)"]
    Triad -->|Lỗi logic / Regression| GitRAG["3. Git & AST Regression RAG<br/>(Multi-Hop Code Archeology, Blast Radius)"]
    
    Runtime --> DebugOrch["Tổng hợp Bằng chứng Forensics (Exit 0 / Grounded Paths)"]
    Trace --> DebugOrch
    GitRAG --> DebugOrch
    DebugOrch --> RootCause["Bàn giao nguyên nhân gốc cho /systematic-debugging"]
```

### 1. Runtime Forensics (Chẩn đoán Runtime Trực Tiếp)
- **Mục tiêu:** Chẩn đoán các triệu chứng sống: rò rỉ bộ nhớ (memory leak), CPU spin ở trạng thái chờ (idle CPU spin), socket leak, nghẽn Garbage Collector (GC thrashing).
- **Phương pháp:** Live instrumentation (đo đạc trực tiếp tiến trình đang hoạt động qua metrics/logs thực tế).

### 2. Trace Forensics (Chẩn đoán Vết Profile Ngoại Tuyến)
- **Mục tiêu:** Bóc tách các artifact profiling ngoại tuyến: `.cpuprofile`, `.heapsnapshot`, Chrome trace JSON, Flamegraph, OTEL spans.
- **Phương pháp:** Trích xuất các hot frames (khung gọi thường xuyên nhất) và retention paths (chuỗi đối tượng giữ bộ nhớ không giải phóng).

### 3. Git & AST Regression RAG (Khảo Cổ Hồi Quy Mã Nguồn Đa Chặng)
Áp dụng cơ chế **Agentic RAG đa chặng** để truy vết chính xác commit gây ra bug hồi quy (regression):

- **Hop 1 (Symbol Anchor & Line History):**
  - Dùng `git log -L <start>,<end>:<file>` để xem toàn bộ lịch sử biến đổi của khối mã bị lỗi.
  - Sử dụng `git log -S "<tên_hàm>" --oneline` để xác định thời điểm ký tự/hàm này được đưa vào hoặc sửa đổi.
- **Hop 2 (Parent Commit & PR Context Traversal):**
  - Truy xuất diff của commit khả nghi (`git show <commit_hash>`).
  - Kiểm tra commit message, PR descriptions để hiểu mục đích ban đầu (intent) của lập trình viên khi sửa đoạn mã đó.
- **Hop 3 (GitNexus Blast Radius & AST Grounding):**
  - Chạy `impact()` và `context()` từ GitNexus để xác định những hàm/module nào đang gọi đến khối mã lỗi.
  - Xác định xem lỗi phát sinh tại chính hàm đó hay do dữ liệu đầu vào từ một caller bên ngoài bị thay đổi format.

---

## Tiêu Chuẩn Báo Cáo Forensics (Evidence-First)

Mọi kết luận từ `/forensics` phải đi kèm:
1. Đường dẫn vật lý của trace file hoặc commit hash xác định (`exit code == 0`).
2. Log trích xuất trực tiếp từ runtime metrics hoặc git log.
3. Không phỏng đoán: Nếu thiếu trace file, khai báo rõ `Chưa đủ dữ liệu runtime` thay vì võ đoán nguyên nhân.
