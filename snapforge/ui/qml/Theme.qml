// 本文件由 tools/gen_qml_tokens.py 自动生成，请勿手改。
// 真相源：design/tokens/*.json（docs/09-视觉设计规范v2.md §0.3）
// tokens-sha256: cd0ab7dadf6285ca
//
// 重新生成：python3 tools/gen_qml_tokens.py

pragma Singleton
import QtQuick

QtObject {
    //: 运行期切换主题；所有颜色令牌都是对它的三元绑定
    property bool isDark: true

    // ---- 颜色令牌（design/tokens/dark.json + light.json）----
    readonly property color accentBar: isDark ? "#5AA0F5" : "#1F6BC4"
    readonly property color accentOnSolid: isDark ? "#FFFFFF" : "#FFFFFF"
    readonly property color accentRing: isDark ? "#8C5AA0F5" : "#8C1F6BC4"
    readonly property color accentSolid: isDark ? "#1570D1" : "#1570D1"
    readonly property color accentSolidHover: isDark ? "#1268C4" : "#1268C4"
    readonly property color accentSolidPressed: isDark ? "#0B57A3" : "#0B57A3"
    readonly property color accentText: isDark ? "#5AA0F5" : "#1F6BC4"
    readonly property color accentTextHover: isDark ? "#7DB6F8" : "#17569E"
    readonly property color accentTextPressed: isDark ? "#4A8FE0" : "#12467F"
    readonly property color accentTint: isDark ? "#245AA0F5" : "#1A1570D1"
    readonly property color accentTintStrong: isDark ? "#385AA0F5" : "#291570D1"
    readonly property color borderDanger: isDark ? "#73FF6B5E" : "#73C42B22"
    readonly property color borderHc: isDark ? "#61FFFFFF" : "#73000000"
    readonly property color borderInteractive: isDark ? "#2EFFFFFF" : "#33000000"
    readonly property color borderInteractiveFocus: isDark ? "#5AA0F5" : "#1F6BC4"
    readonly property color borderInteractiveHover: isDark ? "#4CFFFFFF" : "#52000000"
    readonly property real elevationE0PeakAlpha: isDark ? 0.0 : 0.0
    readonly property real elevationE1Blur: isDark ? 1.5 : 2
    readonly property color elevationE1Color: isDark ? "#000000" : "#101828"
    readonly property int elevationE1OffsetY: isDark ? 1 : 1
    readonly property real elevationE1PeakAlpha: isDark ? 0.28 : 0.06
    readonly property int elevationE1Spread: isDark ? 0 : 0
    readonly property int elevationE2Blur: isDark ? 4 : 6
    readonly property color elevationE2Color: isDark ? "#000000" : "#101828"
    readonly property int elevationE2OffsetY: isDark ? 2 : 3
    readonly property real elevationE2PeakAlpha: isDark ? 0.32 : 0.08
    readonly property int elevationE2Spread: isDark ? 0 : 0
    readonly property int elevationE3Blur: isDark ? 14 : 28
    readonly property color elevationE3Color: isDark ? "#000000" : "#101828"
    readonly property int elevationE3OffsetY: isDark ? 6 : 8
    readonly property real elevationE3PeakAlpha: isDark ? 0.4 : 0.1
    readonly property int elevationE3Spread: isDark ? 0 : 0
    readonly property int elevationE4Blur: isDark ? 28 : 56
    readonly property color elevationE4Color: isDark ? "#000000" : "#101828"
    readonly property int elevationE4OffsetY: isDark ? 12 : 20
    readonly property real elevationE4PeakAlpha: isDark ? 0.46 : 0.14
    readonly property int elevationE4Spread: isDark ? 0 : 0
    readonly property int elevationE5Blur: isDark ? 40 : 40
    readonly property color elevationE5Color: isDark ? "#000000" : "#101828"
    readonly property int elevationE5OffsetY: isDark ? 16 : 16
    readonly property real elevationE5PeakAlpha: isDark ? 0.48 : 0.18
    readonly property string elevationE5Ring: isDark ? "0 0 0 1px rgba(0, 0, 0, 0.36)" : "0 0 0 1px rgba(16, 24, 40, 0.06)"
    readonly property int elevationE5Spread: isDark ? 0 : 0
    readonly property color focusRing: isDark ? "#5AA0F5" : "#1F6BC4"
    readonly property real focusRingContrastBase: isDark ? 6.78 : 4.74
    readonly property real focusRingContrastCard: isDark ? 6.12 : 4.99
    readonly property int focusRingOffset: isDark ? 2 : 2
    readonly property int focusRingWidth: isDark ? 2 : 2
    readonly property int materialBackdropBlur: isDark ? 24 : 24
    readonly property int materialBackdropDownscale: isDark ? 4 : 4
    readonly property real materialBackdropSaturate: isDark ? 0.85 : 0.85
    readonly property color materialEffectiveOverBlack: isDark ? "#111216" : "#D9D9DA"
    readonly property color materialEffectiveOverWhite: isDark ? "#3A3A3F" : "#FCFCFE"
    readonly property color materialInnerHighlightBottom: isDark ? "#0DFFFFFF" : "#33FFFFFF"
    readonly property color materialInnerHighlightTop: isDark ? "#24FFFFFF" : "#B2FFFFFF"
    readonly property color materialOuterStroke: isDark ? "#73000000" : "#1F000000"
    readonly property color materialTint: isDark ? "#D614151A" : "#DBFCFCFE"
    readonly property color materialTintThin: isDark ? "#9E14151A" : "#A8FCFCFE"
    readonly property color scrimDialog: isDark ? "#73000000" : "#52000000"
    readonly property color scrimLocal: isDark ? "#8C0A0B0E" : "#8CFFFFFF"
    readonly property color scrimVeil: isDark ? "#6B000000" : "#6B000000"
    readonly property real scrimVeilBrightness: isDark ? 0.86 : 0.86
    readonly property real scrimVeilDesaturate: isDark ? 0.35 : 0.35
    readonly property color scrimVeilStrong: isDark ? "#94000000" : "#94000000"
    readonly property color semanticDangerSolid: isDark ? "#C93A30" : "#C42B22"
    readonly property color semanticDangerText: isDark ? "#FF6B5E" : "#C42B22"
    readonly property color semanticDangerTint: isDark ? "#24FF6B5E" : "#1AC42B22"
    readonly property color semanticInfoSolid: isDark ? "#1570D1" : "#1570D1"
    readonly property color semanticInfoText: isDark ? "#58A6F0" : "#1F6BC4"
    readonly property color semanticInfoTint: isDark ? "#2458A6F0" : "#1A1F6BC4"
    readonly property color semanticRecording: isDark ? "#FF453A" : "#D92B1F"
    readonly property color semanticRecordingPulse: isDark ? "#66FF453A" : "#59D92B1F"
    readonly property color semanticSuccessSolid: isDark ? "#1B8438" : "#1B7A3E"
    readonly property color semanticSuccessText: isDark ? "#4CC46A" : "#1F7A3D"
    readonly property color semanticSuccessTint: isDark ? "#244CC46A" : "#1A1F7A3D"
    readonly property color semanticWarnSolid: isDark ? "#9A6410" : "#8A5A08"
    readonly property color semanticWarnText: isDark ? "#E0A93B" : "#97650A"
    readonly property color semanticWarnTint: isDark ? "#24E0A93B" : "#1A97650A"
    readonly property color separatorDefault: isDark ? "#1AFFFFFF" : "#1A000000"
    readonly property color separatorHairline: isDark ? "#0FFFFFFF" : "#0F000000"
    readonly property color separatorOnMaterial: isDark ? "#1FFFFFFF" : "#1A000000"
    readonly property color separatorStrong: isDark ? "#29FFFFFF" : "#29000000"
    readonly property color surfaceBase: isDark ? "#131517" : "#F1F2F4"
    readonly property color surfaceCanvas: isDark ? "#0E1013" : "#EAEBED"
    readonly property color surfaceDisabled: isDark ? "#0AFFFFFF" : "#08000000"
    readonly property color surfaceFloat: isDark ? "#313235" : "#FFFFFF"
    readonly property color surfaceHover: isDark ? "#0FFFFFFF" : "#0D000000"
    readonly property color surfaceHoverStrong: isDark ? "#17FFFFFF" : "#14000000"
    readonly property color surfaceInset: isDark ? "#0A0B0E" : "#ECEDEF"
    readonly property color surfaceInsetRaised: isDark ? "#181A1D" : "#F5F6F8"
    readonly property color surfaceOverlay: isDark ? "#292B2E" : "#FFFFFF"
    readonly property color surfacePressed: isDark ? "#33000000" : "#1A000000"
    readonly property color surfaceRaised: isDark ? "#1D1F22" : "#FFFFFF"
    readonly property color surfaceSelected: isDark ? "#245AA0F5" : "#1A1570D1"
    readonly property color surfaceSelectedBar: isDark ? "#5AA0F5" : "#1F6BC4"
    readonly property color surfaceSelectedStrong: isDark ? "#385AA0F5" : "#291570D1"
    readonly property color surfaceSkeleton: isDark ? "#12FFFFFF" : "#0F000000"
    readonly property color surfaceSkeletonShine: isDark ? "#21FFFFFF" : "#1A000000"
    readonly property color textDisabled: isDark ? "#5C5F64" : "#A0A2A5"
    readonly property color textInverse: isDark ? "#17181A" : "#F2F4F8"
    readonly property color textLink: isDark ? "#5AA0F5" : "#1F6BC4"
    readonly property color textOnAccent: isDark ? "#FFFFFF" : "#FFFFFF"
    readonly property color textOnMaterialDisabled: isDark ? "#77797E" : "#8A8C8F"
    readonly property color textOnMaterialPrimary: isDark ? "#F2F4F8" : "#17181A"
    readonly property color textOnMaterialSecondary: isDark ? "#B4B7BD" : "#3E4043"
    readonly property color textOnMaterialTertiary: isDark ? "#8E9196" : "#5B5D60"
    readonly property color textPrimary: isDark ? "#EDEFF4" : "#17181A"
    readonly property color textQuaternary: isDark ? "#63666B" : "#8A8C8F"
    readonly property color textSecondary: isDark ? "#A6A9AF" : "#3E4043"
    readonly property color textTertiary: isDark ? "#85888E" : "#5B5D60"

    // ---- 几何 design/tokens/geometry.json ----
    readonly property string borderColors: "Use separator.* and border.* alpha tokens; never an opaque grey."
    readonly property int borderDefaultLogical: 1
    readonly property string borderDefaultUsage: "输入框、按钮、卡片边、工具条按钮"
    readonly property real borderEmphasisLogical: 1.5
    readonly property string borderEmphasisUsage: "选中态描边、贴图边缘、录屏区域边框"
    readonly property int borderFocusLogical: 2
    readonly property string borderFocusUsage: "焦点环、选区边框外圈"
    readonly property real borderHairlineLogical: 0.5
    readonly property string borderHairlineUsage: "分隔线、卡片外描边、缩略图边框"
    readonly property string elevationE0: "平铺内容：无阴影（列表行、表单行、画布上的卡片默认态）"
    readonly property string elevationE1: "贴合型：悬停时的卡片、缩略图、分段控件槽"
    readonly property string elevationE2: "抬升型：悬停卡片、拖拽中的卡片、下拉框、Tooltip"
    readonly property string elevationE3: "浮层型：菜单、弹出面板、属性弹层、详情预览面板"
    readonly property string elevationE4: "模态型：设置窗口、OCR 窗口、确认对话框、录屏完成面板"
    readonly property string elevationE5: "悬浮于未知像素之上：截图工具条、录屏控制条、贴图悬停条、Toast、倒计时"
    readonly property string iconsBase: "Lucide (ISC). 24x24 viewBox, 2px stroke, round cap, round join, 2px corner radius."
    readonly property int iconsHitTargetPadding14: 10
    readonly property int iconsHitTargetPadding16: 12
    readonly property int iconsHitTargetPadding18: 12
    readonly property int iconsHitTargetPadding20: 12
    readonly property int iconsHitTargetPadding24: 8
    readonly property real iconsStrokeBySize14: 1.4
    readonly property real iconsStrokeBySize16: 1.5
    readonly property real iconsStrokeBySize18: 1.6
    readonly property real iconsStrokeBySize20: 1.75
    readonly property real iconsStrokeBySize24: 2.0
    readonly property string radiusConcentricRule: "当一个元素与父容器同处一个圆角内且四周留白相等时，子元素半径 = 父半径 − 留白，下限 4px。例：卡片 r=12、内边距 8 → 与卡片四角对齐的子元素 r=4；不与父圆角对齐的子元素仍按 byHeight 取值。"
    readonly property int radiusFull: 9999
    readonly property int radiusLg: 12
    readonly property int radiusMd: 8
    readonly property int radiusNone: 0
    readonly property string radiusPills: "开关轨道、状态胶囊、头像、录制红点使用 radius.full。除此之外禁止胶囊：当前版本的工具栏按钮（30×30 圆角 8）与提示条（全圆角）混用两种语言。"
    readonly property int radiusSm: 6
    readonly property int radiusXl: 16
    readonly property int radiusXs: 4
    readonly property int spacing0: 0
    readonly property int spacing1: 1
    readonly property int spacing10: 10
    readonly property int spacing12: 12
    readonly property int spacing16: 16
    readonly property int spacing2: 2
    readonly property int spacing20: 20
    readonly property int spacing24: 24
    readonly property int spacing32: 32
    readonly property int spacing4: 4
    readonly property int spacing40: 40
    readonly property int spacing48: 48
    readonly property int spacing6: 6
    readonly property int spacing64: 64
    readonly property int spacing8: 8
    readonly property int spacing80: 80
    readonly property int spacingSemanticControlMaxWidth: 280
    readonly property int spacingSemanticDetailPaneWidth: 320
    readonly property int spacingSemanticFieldMinWidth: 160
    readonly property int spacingSemanticGapInline: 8
    readonly property int spacingSemanticGapInlineLg: 12
    readonly property int spacingSemanticGapInlineSm: 6
    readonly property int spacingSemanticGapInlineXs: 4
    readonly property int spacingSemanticGapPage: 32
    readonly property int spacingSemanticGapSection: 24
    readonly property int spacingSemanticGapStack: 12
    readonly property int spacingSemanticGapStackLg: 16
    readonly property int spacingSemanticGapStackSm: 8
    readonly property int spacingSemanticNavRailWidth: 240
    readonly property int spacingSemanticPadCard: 12
    readonly property int spacingSemanticPadControlX: 12
    readonly property int spacingSemanticPadControlY: 6
    readonly property int spacingSemanticPadPageX: 24
    readonly property int spacingSemanticPadPageY: 20
    readonly property int spacingSemanticPadPanel: 16
    readonly property int spacingSemanticPadToolbarX: 8
    readonly property int spacingSemanticPadToolbarY: 6
    readonly property int spacingSemanticPadWindowX: 20
    readonly property int spacingSemanticPadWindowY: 16
    readonly property int spacingSemanticRowHeight: 40
    readonly property int spacingSemanticRowHeightComfortable: 48
    readonly property int spacingSemanticRowHeightCompact: 32
    readonly property int spacingSemanticSearchFieldWidthMax: 520
    readonly property int spacingSemanticSearchFieldWidthMin: 240
    readonly property int spacingSemanticSettingNavWidth: 200
    readonly property int spacingSemanticStatusbarHeight: 36
    readonly property int spacingSemanticTitlebarHeight: 44
    readonly property int spacingSemanticToolbarHeight: 44

    // ---- 动效时长 design/tokens/motion.json ----
    readonly property int durationBaseMs: 200
    readonly property int durationCinematicMs: 800
    readonly property int durationDeliberateMs: 560
    readonly property int durationFastMs: 140
    readonly property int durationInstantMs: 0
    readonly property int durationMicroMs: 90
    readonly property int durationModerateMs: 280
    readonly property int durationSlowMs: 400

    // ---- 排版 design/tokens/typography.json ----
    readonly property int typeBodyLetterSpacing: 0
    readonly property int typeBodyLinePx: 20
    readonly property int typeBodyPx: 13
    readonly property int typeBodyStrongLetterSpacing: 0
    readonly property int typeBodyStrongLinePx: 20
    readonly property int typeBodyStrongPx: 13
    readonly property int typeBodyStrongWeight: 600
    readonly property int typeBodyWeight: 400
    readonly property int typeCaptionLetterSpacing: 0
    readonly property int typeCaptionLinePx: 16
    readonly property int typeCaptionPx: 12
    readonly property real typeCaptionStrongLetterSpacing: 0.06
    readonly property int typeCaptionStrongLinePx: 14
    readonly property int typeCaptionStrongPx: 11
    readonly property int typeCaptionStrongWeight: 600
    readonly property int typeCaptionWeight: 400
    readonly property real typeDisplayLetterSpacing: -0.02
    readonly property int typeDisplayLinePx: 40
    readonly property int typeDisplayPx: 34
    readonly property int typeDisplayWeight: 700
    readonly property real typeMetricLetterSpacing: 0.01
    readonly property real typeMetricLgLetterSpacing: 0.01
    readonly property int typeMetricLgLinePx: 20
    readonly property int typeMetricLgPx: 15
    readonly property int typeMetricLgWeight: 600
    readonly property int typeMetricLinePx: 18
    readonly property int typeMetricPx: 13
    readonly property int typeMetricWeight: 600
    readonly property real typeMicroLetterSpacing: 0.02
    readonly property int typeMicroLinePx: 13
    readonly property int typeMicroPx: 10
    readonly property int typeMicroWeight: 500
    readonly property int typeMonoLetterSpacing: 0
    readonly property int typeMonoLinePx: 16
    readonly property int typeMonoPx: 12
    readonly property int typeMonoWeight: 500
    readonly property real typeTitle1LetterSpacing: -0.01
    readonly property int typeTitle1LinePx: 28
    readonly property int typeTitle1Px: 22
    readonly property int typeTitle1Weight: 600
    readonly property real typeTitle2LetterSpacing: -0.005
    readonly property int typeTitle2LinePx: 24
    readonly property int typeTitle2Px: 17
    readonly property int typeTitle2Weight: 600
    readonly property int typeTitle3LetterSpacing: 0
    readonly property int typeTitle3LinePx: 20
    readonly property int typeTitle3Px: 15
    readonly property int typeTitle3Weight: 600

    // ---- 字体栈 design/tokens/typography.json ----
    readonly property string fontSans: "Inter, Inter Variable, SF Pro Text, HarmonyOS Sans SC, HarmonyOS Sans, Noto Sans CJK SC, Source Han Sans SC, Source Han Sans CN, Noto Sans SC, Ubuntu, Noto Sans, DejaVu Sans, sans-serif"
    readonly property string fontMono: "JetBrains Mono, SF Mono, Noto Sans Mono CJK SC, Ubuntu Mono, DejaVu Sans Mono, monospace"
    readonly property string fontNumeric: "Inter, SF Pro Text, HarmonyOS Sans SC, Noto Sans CJK SC, Ubuntu, DejaVu Sans, sans-serif"

}
