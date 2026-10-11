"""偏移估计：全范围 NCC 模板匹配 + 多峰候选残差仲裁 + 模板级联.

算法路线（业界交叉验证后的选择，见 ``docs/13-长截图重写设计.md`` §3）：

* **模板**：新帧「固定区之下」的顶部条带，高度 = ``template_ratio × H``
  （long-shot-rs 用 20%）。用新帧顶部而不是旧帧底部做模板的原因：
  拼接方向永远是「旧内容的下面接新内容」，新帧顶部就是旧帧底部的延续，
  在旧帧里搜它，命中的位置直接给出重叠行数。
* **度量**：``cv2.matchTemplate(TM_CCOEFF_NORMED)``（deepin 实测六种度量后
  的选型：归一化让亮度漂移不影响结果；OpenCV 对大模板自动走 DFT，
  1080p 毫秒级）。无 cv2 时退化为 numpy 行剖面 NCC。
* **可检测范围的物理约束**：位移 ``k`` 的重叠区只有 ``H − k`` 行，
  模板必须完全落在重叠区内 —— 所以单尺度模板的可检测上限是
  ``H − template_h``。**模板级联**（140 → 70 → 56）把这个上限推到
  ``H − 56``：快速滚动（一次手势滚出大步进）先用大模板（证据强），
  验证失败自动降小模板再试，把「滚快了一点」从失败变成成功。
* **多峰候选残差仲裁**：周期内容（重复表头/卡片）会在多个 lag 上给出
  高 NCC 峰（实测合成页假峰 0.981 与真峰 1.0 并存）。取前 5 个**局部
  峰值**按分数降序逐个做重叠区逐像素平均绝对差验证，第一个通过的就是
  结果 —— NCC 高但残差大 = 动画/时钟污染了模板，拒绝。
* **验证**：残差只在重叠区计算、要求重叠 ≥ ``_MIN_OVERLAP`` 行，
  小模板的证据弱由「残差阈值不变 + 重叠行数下限」补偿。

所有输入输出都是 **PHYS 像素**；图像为 BGR uint8。
"""

from __future__ import annotations

from dataclasses import dataclass

from .params import ScrollParams

__all__ = [
    "HAS_CV2",
    "MatchResult",
    "gray_from_bgr",
    "estimate_offset",
]

try:  # cv2 可选：没有时退化为 numpy 剖面 NCC，精度略低但功能完整
    import cv2

    HAS_CV2 = True
except ImportError:  # pragma: no cover - 打包环境带 opencv
    cv2 = None  # type: ignore[assignment]
    HAS_CV2 = False

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

#: 残差验证要求的最小重叠行数。少于此数的重叠证据不足（几行像素的
#: 巧合相同太容易），直接视为失败而不是硬拼。
_MIN_OVERLAP = 56

#: 模板级联比例：大模板证据强、范围小；验证失败自动降档再试。
_TEMPLATE_SCALES = (1.0, 0.5, 0.25)

#: 残差验证阈值（重叠区平均绝对差，灰阶 0~255）。静止稳定帧的正确对齐
#: 残差 ≈ 0（确定性渲染）；≤12 留给压缩伪影/抗锯齿抖动。
_RESIDUAL_OK = 12.0
#: best_guess 的残差上限（黄）：分数不足但残差尚可，拼一次让用户检查。
_RESIDUAL_GUESS = 24.0


@dataclass(frozen=True)
class MatchResult:
    """两帧之间的偏移估计结果。

    ``status`` 三态（ShareX 三色状态机）：

    * ``"ok"``        —— NCC ≥ ncc_accept 且残差验证通过，可以硬拼（绿）；
    * ``"best_guess"``—— 分数不足但 ≥ best_guess_floor，用该偏移拼一次并标黄；
    * ``"failed"``    —— 无法可靠对齐，丢帧（红）。
    """

    status: str          # "ok" | "best_guess" | "failed" | "same"
    shift: int = 0       # 净位移（旧帧向下平移的 PHYS px；≥ min_shift）
    overlap: int = 0     # 重叠区高度（PHYS px）
    score: float = 0.0   # NCC 峰值 ∈ [-1, 1]
    residual: float = 0.0  # 重叠区平均绝对差（灰阶 0~255）


def gray_from_bgr(image):  # noqa: ANN001, ANN201 - ndarray | None
    """BGR uint8 → 2D 灰度 uint8。"""
    if image is None or np is None:
        return None
    if image.ndim == 2:
        return image
    # Rec.601 加权，与 cv2.cvtColor(BGR2GRAY) 一致；向量化实现省一次库调用
    r = image[:, :, 2].astype(np.uint16)
    g = image[:, :, 1].astype(np.uint16)
    b = image[:, :, 0].astype(np.uint16)
    gray = (r * 77 + g * 151 + b * 20) >> 8
    return gray.astype(np.uint8)


def _base_template_height(viewport_h: int, params: ScrollParams) -> int:
    """模板高度：比例化 + 下限，且不超过视口一半（保证留有重叠区）。"""
    height = max(int(params.template_ratio * viewport_h), params.template_min)
    return min(height, max(params.template_min, viewport_h // 2))


def _residual(gray_a, gray_b, shift: int) -> float:  # noqa: ANN001
    """重叠区的平均绝对差（灰阶）。``shift`` 语义同 :func:`estimate_offset`。"""
    rows_a = int(gray_a.shape[0])
    overlap = min(rows_a - shift, int(gray_b.shape[0]))
    if overlap <= 0:
        return 255.0
    return float(np.mean(np.abs(
        gray_a[shift: shift + overlap].astype(np.int16)
        - gray_b[:overlap].astype(np.int16))))


def estimate_offset(prev_gray, new_gray, params: ScrollParams, *,
                    last_shift: int = 0, fixed_top: int = 0) -> MatchResult:
    """估计 ``new_gray`` 相对 ``prev_gray`` 的向下净位移。

    ``prev_gray`` 是上一帧稳定帧（旧），``new_gray`` 是刚抓到的稳定帧（新）。
    约定 ``shift = k`` 表示视口向下平移了 ``k`` 行：新帧顶部 ``(H − k)``
    行是旧内容（重叠区），最后 ``k`` 行是新内容。

    ``fixed_top`` 是固定顶带高度（吸顶导航等）：它出现在**每一帧**的同一
    位置，不携带任何滚动信息 —— 必须从模板里排除，否则它以近乎满分的
    相关性主导匹配，把峰值拖向任意对齐。

    ``last_shift`` 保留为兼容参数（当前不参与窗口限制：全范围搜索 +
    残差仲裁比收窄窗口更稳，收窄会把「用户突然放慢」的真值挡在窗外）。
    """
    del last_shift
    if prev_gray is None or new_gray is None or np is None:
        return MatchResult(status="failed")

    rows = min(int(prev_gray.shape[0]), int(new_gray.shape[0]))
    if rows < 32:
        return MatchResult(status="failed")

    # 完全相同的两帧：到底或用户停手（判停与去重都在调用方，这里只报告）
    if prev_gray.shape == new_gray.shape and bool(np.array_equal(prev_gray, new_gray)):
        return MatchResult(status="same", score=1.0, residual=0.0)

    # 固定顶带排除：从两帧的**有效内容区**（顶带之下）做匹配。
    # shift 语义保持不变：对齐点按完整帧坐标报告。
    skip = max(0, min(int(fixed_top), rows // 3))
    prev_active = prev_gray[skip:] if skip else prev_gray
    new_active = new_gray[skip:] if skip else new_gray
    active_rows = rows - skip

    base_th = _base_template_height(active_rows, params)
    if base_th < 16 or base_th >= active_rows:
        return MatchResult(status="failed")

    # 三段式搜索（性能关键，连续 30fps 流的预算是每帧 <30ms）：
    # 1) **小位移快路径**：全分辨率、窗口 [min_shift−8, 小位移上限]，模板
    #    大、窗口小 → ~3ms。连续流相邻帧位移大多落在这里，绝大多数帧到此
    #    结束（真值分数 ≈1.0，直接定级）；
    # 2) 快路径无峰值 → 粗匹配在 **1/4 降采样**图上全范围搜（16× 提速），
    #    三个尺度全跑，取残差最小候选（大位移/快滚走这条）；
    # 3) 粗值回全分辨率精匹配 ±4px。
    down = 4
    small_prev = _downsample(prev_active, down)
    small_new = _downsample(new_active, down)
    small_rows = small_prev.shape[0]
    small_base_th = max(base_th // down, params.template_min // 2, 12)

    best: MatchResult | None = None
    best_lag = -1
    big_template_h = min(base_th, active_rows - _MIN_OVERLAP - 1)

    # ---- 1) 小位移快路径（全分辨率、大模板、窄窗）----
    if big_template_h >= 16:
        fast = _fast_small_shift(prev_active, new_active, big_template_h, params)
        if fast is not None:
            lag, score = fast
            residual = _residual(prev_active, new_active, lag)
            best = MatchResult(status="failed", shift=lag,
                               overlap=active_rows - lag, score=score,
                               residual=residual)
            best_lag = lag

    # ---- 2) 降采样全范围粗匹配（快路径无果时）----
    if best is None:
        for scale in _TEMPLATE_SCALES:
            template_h = max(int(small_base_th * scale), 8)
            if template_h >= small_rows:
                continue
            template = np.ascontiguousarray(small_new[:template_h])
            search_area = np.ascontiguousarray(small_prev[:small_rows])
            scores = cv2.matchTemplate(search_area, template,
                                       cv2.TM_CCOEFF_NORMED).ravel()
            peaks = _top_peaks(scores, k=3)
            for lag_small, score in peaks:
                lag = lag_small * down
                if lag < params.min_shift or active_rows - lag < _MIN_OVERLAP:
                    continue
                residual = _residual(prev_active, new_active, lag)
                candidate = MatchResult(status="failed", shift=lag,
                                        overlap=active_rows - lag,
                                        score=score, residual=residual)
                if (best is None or candidate.residual < best.residual
                        or (candidate.residual == best.residual
                            and score > best.score)):
                    # 残差最小者胜出（周期内容的同相位假峰 NCC 同样高，
                    # 只有残差能区分）；精匹配只对这一个候选做。
                    best = candidate
                    best_lag = lag
            if active_rows - max(int(base_th * scale), params.template_min) \
                    <= _MIN_OVERLAP:
                break

    if best is None or best_lag < 0:
        return MatchResult(status="failed")

    # ---- 3) 全分辨率精匹配（粗值 ± 半径）----
    refined_lag, refined_score = _refine_full(
        prev_active, new_active, best_lag, big_template_h)
    if refined_lag >= 0:
        residual = _residual(prev_active, new_active, refined_lag)
        if refined_score < best.score - 0.05 or residual > best.residual + 6.0:
            refined_lag, refined_score = best_lag, best.score
            residual = best.residual
    else:
        refined_lag, refined_score = best_lag, best.score
        residual = best.residual

    overlap = active_rows - refined_lag
    if refined_lag < params.min_shift:
        return MatchResult(status="same", shift=0, overlap=active_rows,
                           score=refined_score, residual=residual)
    if refined_score >= params.ncc_accept and residual <= _RESIDUAL_OK:
        return MatchResult(status="ok", shift=refined_lag,
                           overlap=overlap, score=refined_score,
                           residual=residual)
    if params.best_guess_floor <= refined_score < params.ncc_accept \
            and residual <= _RESIDUAL_GUESS:
        return MatchResult(status="best_guess", shift=refined_lag,
                           overlap=overlap, score=refined_score,
                           residual=residual)
    return MatchResult(status="failed", shift=refined_lag,
                       overlap=overlap, score=refined_score,
                       residual=residual)


#: 小位移快路径的搜索上限（PHYS px）。连续 30fps 流的相邻帧位移几乎总在
#: 此范围内（6000 px/s ÷ 30fps = 200px）；超出才走降采样全范围路径。
_FAST_SHIFT_MAX = 260


def _fast_small_shift(prev_gray, new_gray,  # noqa: ANN001
                      template_h: int, params: ScrollParams):
    """全分辨率窄窗匹配小位移。返回 ``(lag, score)`` 或 ``None``。

    窗口 ``[min_shift − 8, _FAST_SHIFT_MAX]``：每个 lag 都有 ≥ 最小重叠的
    验证空间。除峰值阈值外还要求**残差验证**通过 —— 周期内容（重复卡片/
    条纹）在同相位假峰处 NCC 同样 ≈1.0，NCC 挡不住它，残差才挡得住
    （残差最小仲裁在全范围路径里做，快路径是"单候选 + 严验证"）。
    验证不过返回 None（交给全范围路径）。
    """
    if not HAS_CV2 or np is None:
        return None
    rows = min(int(prev_gray.shape[0]), int(new_gray.shape[0]))
    lo = max(1, params.min_shift - 8)
    hi = min(_FAST_SHIFT_MAX, rows - template_h - 1)
    if hi <= lo or template_h >= rows:
        return None
    template = np.ascontiguousarray(new_gray[:template_h])
    search = np.ascontiguousarray(prev_gray[lo:hi + template_h])
    scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED).ravel()
    if scores.size == 0:
        return None
    order = np.argsort(scores)[::-1][:3]
    for index in order:
        lag = lo + int(index)
        score = float(scores[index])
        if score < params.ncc_accept:
            break
        if rows - lag < _MIN_OVERLAP:
            continue
        if _residual(prev_gray, new_gray, lag) <= _RESIDUAL_OK:
            return lag, score
    return None


def _downsample(gray, factor: int):  # noqa: ANN001, ANN201
    """盒式降采样（area 插值）：文字/边缘在 1/4 下仍保留行结构。"""
    if factor <= 1 or not HAS_CV2:
        return gray
    height, width = gray.shape
    small = cv2.resize(gray, (width // factor, height // factor),
                       interpolation=cv2.INTER_AREA)
    return small


def _refine_full(prev_gray, new_gray, coarse_lag: int,  # noqa: ANN001
                 template_h: int, radius: int = 4) -> tuple[int, float]:
    """全分辨率局部精匹配：粗值 ± ``radius`` 内取 NCC 峰。失败返回 (-1, 0)。

    搜索窗必须完整容纳模板（``[lo−radius, hi+radius+template_h)``），
    否则模板悬空、匹配无意义。
    """
    if not HAS_CV2 or np is None:
        return coarse_lag, 0.0
    rows = min(int(prev_gray.shape[0]), int(new_gray.shape[0]))
    lo = max(1, coarse_lag - radius)
    hi = min(coarse_lag + radius, rows - max(16, template_h // 2))
    if hi <= lo:
        return coarse_lag, 0.0
    template = np.ascontiguousarray(new_gray[:template_h])
    window_lo = max(0, lo - radius)
    window_hi = min(rows, hi + radius + template_h)
    search = np.ascontiguousarray(prev_gray[window_lo:window_hi])
    if search.shape[0] <= template_h:
        return coarse_lag, 0.0
    scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED).ravel()
    if scores.size == 0:
        return coarse_lag, 0.0
    best_index = int(np.argmax(scores))
    return window_lo + best_index, float(scores[best_index])


def _match_once(prev_gray, new_gray, rows: int, template_h: int,  # noqa: ANN001
                params: ScrollParams, skip: int = 0) -> MatchResult:
    """单尺度匹配：全范围搜索 → 多峰候选 → 残差仲裁。

    ``skip`` 是两图顶部被排除的固定顶带行数：候选 lag 与残差都在
    **活动坐标系**里，报告 shift 时加回 ``skip`` —— 活动区顶对齐搜索图
    的 ``y`` 处，意味着完整帧的对齐点也是 ``y``（两帧顶部被裁掉的行数
    相同，坐标天然一致），但「重叠行数」按活动区行数计。

    仲裁规则：对所有候选计算重叠区残差，**选残差最小者**定级。
    为什么不是「首个过阈值的」：周期内容（条纹/重复卡片）在相位一致的
    假峰处残差也很低（实测合成页假峰 9.9 vs 真峰 0.0，都低于 12），
    按分数顺序早停会选中先出现的假峰；最小残差在正常页面与周期页面
    都唯一指向真实对齐。
    """
    template = np.ascontiguousarray(new_gray[:template_h])

    if HAS_CV2:
        search_area = np.ascontiguousarray(prev_gray[:rows])
        scores = cv2.matchTemplate(search_area, template, cv2.TM_CCOEFF_NORMED)
        # matchTemplate 结果里位置 y 对应模板顶在搜索图中的位置。
        # 模板取自新帧（活动区）顶部，因此 y == lag。
        candidates = _top_peaks(scores.ravel(), k=5)
    else:
        lag_scores = _numpy_scores(template, prev_gray[:rows], rows)
        candidates = _top_from_array(lag_scores, k=5)

    if not candidates:
        return MatchResult(status="failed")

    evaluated: list[tuple[float, float, int]] = []  # (residual, score, lag)
    for lag, score in candidates:
        if rows - lag < _MIN_OVERLAP:
            continue  # 重叠不足：残差验证没有意义
        # 残差验证在活动坐标系进行（固定顶带不携带对齐信息）
        residual = _residual(prev_gray, new_gray, lag)
        evaluated.append((residual, score, lag))

    # min_shift 之下的候选 = 内容没动（对齐点在 0 附近）
    evaluated.sort()  # 按残差升序
    best_residual, best_score, best_lag = evaluated[0]
    overlap = rows - best_lag
    if best_lag < params.min_shift:
        return MatchResult(status="same", shift=0, overlap=rows,
                           score=best_score, residual=best_residual)
    if best_score >= params.ncc_accept and best_residual <= _RESIDUAL_OK:
        return MatchResult(status="ok", shift=best_lag, overlap=overlap,
                           score=best_score, residual=best_residual)
    if params.best_guess_floor <= best_score < params.ncc_accept \
            and best_residual <= _RESIDUAL_GUESS:
        return MatchResult(status="best_guess", shift=best_lag, overlap=overlap,
                           score=best_score, residual=best_residual)
    return MatchResult(status="failed", shift=best_lag, overlap=overlap,
                       score=best_score, residual=best_residual)


def _top_peaks(flat_scores, *, k: int = 5,  # noqa: ANN001
               min_separation: int = 8) -> list[tuple[int, float]]:
    """从 1D NCC 分数图取前 ``k`` 个峰值（按分数降序）。

    峰间最小间隔 ``min_separation``：真峰两侧的相邻 lag 分数几乎一样高，
    它们不是独立候选，只会浪费仲裁次数。
    """
    if np is None or flat_scores.size == 0:
        return []
    scores = np.asarray(flat_scores, dtype=np.float32)
    order = np.argsort(scores)[::-1]
    picked: list[tuple[int, float]] = []
    for index in order:
        lag = int(index)
        value = float(scores[index])
        if value <= -1.0 or len(picked) >= k:
            break
        if all(abs(lag - other) >= min_separation for other, _ in picked):
            picked.append((lag, value))
    return picked


def _numpy_scores(template, search_area, rows: int):  # noqa: ANN001, ANN201
    """无 cv2 的退化匹配：行剖面 NCC 逐 lag 打分（下标 = lag − 1）。"""
    if np is None:
        return []
    prof_t = template.reshape(template.shape[0], -1).mean(axis=1)
    prof_s = search_area.reshape(search_area.shape[0], -1).mean(axis=1)
    max_lag = max(0, rows - template.shape[0])
    scores = np.full(max_lag, -1.0, dtype=np.float32)
    t_centered = prof_t - prof_t.mean()
    if float(np.sqrt((t_centered ** 2).sum())) < 1e-6:
        return scores
    for lag in range(1, max_lag + 1):
        if rows - lag < _MIN_OVERLAP:
            break
        s_seg = prof_s[lag:]
        s_centered = s_seg - s_seg.mean()
        length = min(s_centered.shape[0], t_centered.shape[0])
        num = float((s_centered[:length] * t_centered[:length]).sum())
        den = float(np.sqrt((s_centered[:length] ** 2).sum()
                            * (t_centered[:length] ** 2).sum()))
        scores[lag - 1] = num / den if den > 1e-6 else -1.0
    return scores


def _top_from_array(lag_scores, *, k: int = 5):  # noqa: ANN001
    """numpy 退化路径的候选提取（下标 i 的分数对应 lag = i + 1）。"""
    if np is None or lag_scores.size == 0:
        return []
    order = np.argsort(lag_scores)[::-1]
    picked: list[tuple[int, float]] = []
    for index in order:
        picked.append((int(index) + 1, float(lag_scores[index])))
        if len(picked) >= k:
            break
    return picked
