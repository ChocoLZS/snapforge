// SnapForge 主窗口（截图库）—— QtQuick/QML 版
//
// 为什么用 QML 而不是 QSS 手写：截图工具的**捕捉面**（遮罩/贴图/词条）必须
// override-redirect + 逐像素透明 + 亚帧延迟，实测只有 Qt 系能做（Flutter 的
// Linux 透明背景 issue 开了 5 年；Electron 只能做 managed 窗口，会漏掉任务栏）。
// 既然捕捉面必然留在 Qt，静态界面也用 QML 就能**一套技术栈、一种观感**，
// 而不是 Electron+Qt 那种两套 UI 互相打架。
//
// 所有颜色/圆角/间距/动效都取自 Theme 单例（由 design/tokens/*.json 生成），
// 本文件里不允许出现硬编码颜色。

import QtQuick
import SnapForge.Theme 1.0
import QtQuick.Controls
import QtQuick.Layouts
import "components"

Window {
    id: win
    width: 1280; height: 820
    minimumWidth: 900; minimumHeight: 560
    visible: true
    color: Theme.surfaceCanvas
    title: "SnapForge 闪构 · 截图库"
    flags: Qt.Window | Qt.FramelessWindowHint

    // 主题化按钮：kind = "ghost"（次要）| "danger"（危险主操作）
    // QtQuick.Controls 的默认按钮样式与全暗色主题格格不入（用户反馈"UI 很差"），
    // 对话框/批量条一律用这个组件。
    component ThemedButton: Button {
        id: tb
        property string kind: "ghost"
        implicitHeight: 32
        padding: 0
        leftPadding: 16; rightPadding: 16
        contentItem: Text {
            text: tb.text
            color: tb.kind === "danger" ? "#FFFFFF" : Theme.textPrimary
            font.pixelSize: 13
            font.weight: tb.kind === "danger" ? Font.DemiBold : Font.Medium
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle {
            radius: 8
            color: {
                if (tb.kind === "danger")
                    return tb.enabled ? (tb.hovered ? Qt.lighter(Theme.semanticDangerSolid, 1.15)
                                                    : Theme.semanticDangerSolid) : Theme.surfaceInset
                if (!tb.enabled)
                    return Theme.surfaceInset
                return tb.hovered ? Theme.surfaceHoverStrong : Theme.surfaceRaised
            }
            border.width: tb.kind === "danger" ? 0 : 1
            border.color: tb.enabled && tb.kind === "ghost"
                          ? (tb.hovered ? Theme.textSecondary : Theme.separatorStrong)
                          : "transparent"
            Behavior on color { ColorAnimation { duration: 110 } }
        }
    }

    // 主题化确认对话框骨架：标题 + 正文 + 自定义 footer
    component ThemedDialog: Dialog {
        modal: true
        dim: true
        // Dialog 是 Popup：不设锚点就默认落在父项 (0,0) —— 曾经弹在窗口左上角
        // 盖住侧栏，用户以为「点删除没反应」。必须显式居中。
        anchors.centerIn: parent
        // 不给 NoButton 的话默认样式会生成一条空的 DialogButtonBox（灰色横条）
        standardButtons: Dialog.NoButton
        padding: 20
        Overlay.modal: Rectangle { color: Qt.rgba(0, 0, 0, 0.45) }
        width: 400
        background: Rectangle {
            radius: Theme.radiusLg
            color: Theme.surfaceOverlay
            border.width: 1
            border.color: Theme.separatorStrong
        }
        // 自定义 header 时 Dialog 不再渲染 title 文本，需要自己画
        //（header/footer 区域不吃 Dialog 的 padding，边距自己管）
        header: Item {
            implicitHeight: headText.implicitHeight + 18
            Text {
                id: headText
                anchors.left: parent.left
                anchors.top: parent.top
                anchors.leftMargin: 20
                anchors.topMargin: 18
                text: title !== "" ? title : "确认操作"
                color: Theme.textPrimary
                font.pixelSize: 15; font.weight: Font.DemiBold
            }
        }
        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 120 }
            NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: 120
                              easing.type: Easing.OutCubic }
        }
    }

    property var api: null
    property bool isDark: true
    property string searchText: ""
    property string kindFilter: ""
    property bool favoritesOnly: false
    property var records: []
    property var stats: ({total: 0, favorites: 0, mb: 0})
    property var selectedId: -1
    property bool batchMode: false
    property var checkedIds: []
    property string toastText: ""
    property int columns: 4
    //: 当前页面："library"（默认）或 "settings"（整窗覆盖）
    property string pageView: "library"

    function reload() {
        if (!api) return
        records = api.items(searchText, kindFilter, favoritesOnly, 400)
        stats = api.stats()
    }
    function toast(msg) { toastText = msg; toastTimer.restart() }
    function isChecked(id) { return checkedIds.indexOf(id) >= 0 }
    property bool allVisibleChecked: records.length > 0
                                     && checkedIds.length >= records.length
    function toggleCheckAll() {
        checkedIds = allVisibleChecked ? [] : records.map(function(r) { return r.id })
    }
    function toggleChecked(id) {
        var next = checkedIds.slice()
        var at = next.indexOf(id)
        if (at >= 0) next.splice(at, 1); else next.push(id)
        checkedIds = next
    }
    function selectedRecord() {
        for (var i = 0; i < records.length; i++)
            if (records[i].id === selectedId) return records[i]
        return null
    }

    // 注意：本文件声明了 ``property var api``，它会**遮蔽**上下文属性 ``api``。
    // 宿主是 load() 之后才 setProperty("api", bridge) 的，而 Component.onCompleted
    // 在那之前就执行了 —— 那时 api 还是 null，reload() 直接返回，界面永远是空状态。
    // 所以数据加载必须挂在 **api 属性变化**上，而不是 onCompleted。
    onApiChanged: {
        if (!api) return
        isDark = api.isDark()
        reload()
    }

    Connections {
        target: win.api
        function onChanged() { win.reload() }
        function onToast(message) { win.toast(message) }
    }

    Timer { id: searchDebounce; interval: 140; onTriggered: win.reload() }
    Timer { id: toastTimer; interval: 2200; onTriggered: win.toastText = "" }

    // ================================================================ 背景
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0.0; color: Theme.surfaceCanvas }
            GradientStop { position: 1.0; color: Theme.surfaceBase }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // ============================================================ 标题栏
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 46
            color: "transparent"

            MouseArea {                       // 拖动窗口
                anchors.fill: parent
                onPressed: win.startSystemMove()
            }

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 16
                anchors.rightMargin: 10
                spacing: 10

                Rectangle {
                    width: 22; height: 22; radius: 7
                    gradient: Gradient {
                        GradientStop { position: 0.0; color: Theme.accentSolid }
                        GradientStop { position: 1.0; color: Theme.accentSolidPressed }
                    }
                    Text {
                        anchors.centerIn: parent; text: "S"
                        color: Theme.accentOnSolid
                        font.pixelSize: 13; font.weight: Font.Bold
                    }
                }
                Text {
                    text: "SnapForge 闪构"
                    color: Theme.textPrimary
                    font.pixelSize: 13; font.weight: Font.DemiBold
                }
                Text {
                    text: "截图库"
                    color: Theme.textTertiary
                    font.pixelSize: 13
                }
                Item { Layout.fillWidth: true }

                IconButton {
                    api: win.api
                    iconName: "settings"
                    tip: "设置 (Ctrl+Alt+,)"
                    box: 28
                    onClicked: win.pageView = win.pageView === "settings" ? "library" : "settings"
                }
                IconButton { api: win.api; iconName: "minus"; tip: "最小化"; box: 28
                             onClicked: win.showMinimized() }
                IconButton { api: win.api; iconName: "fullscreen"; tip: "最大化"; box: 28
                             onClicked: win.visibility === Window.Maximized
                                        ? win.showNormal() : win.showMaximized() }
                IconButton { api: win.api; iconName: "close"; tip: "关闭"; box: 28
                             onClicked: win.close() }
            }
        }

        // ============================================================ 主体
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 0

            // ---------------------------------------------------- 左侧导航
            Rectangle {
                Layout.preferredWidth: 232
                Layout.fillHeight: true
                color: Theme.surfaceCanvas
                Rectangle {                       // 右侧发丝分隔线
                    anchors.right: parent.right; width: 1; height: parent.height
                    color: Theme.separatorDefault
                }

                Flickable {
                    anchors.fill: parent
                    anchors.margins: 12
                    contentHeight: navColumn.implicitHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds

                    ColumnLayout {
                        id: navColumn
                        width: parent.width
                        spacing: 2

                        Repeater {
                            model: [
                                { group: "截图", items: [
                                    { t: "区域截图", i: "region",   a: "region",   k: "Ctrl+Alt+A" },
                                    { t: "窗口截图", i: "window",   a: "window",   k: "Ctrl+Alt+W" },
                                    { t: "全屏截图", i: "monitor",  a: "full",     k: "Ctrl+Alt+F" },
                                    { t: "上次区域", i: "repeat",   a: "repeat",   k: "Ctrl+Alt+R" },
                                    { t: "延时截图", i: "delay",    a: "delay",    k: "Ctrl+Alt+D" } ] },
                                { group: "录屏与识别", items: [
                                    { t: "滚动长截图", i: "scrollshot", a: "scroll",      k: "Ctrl+Alt+L" },
                                    { t: "区域录屏",   i: "record",     a: "record",      k: "Ctrl+Alt+S" },
                                    { t: "全屏录屏",   i: "record-ring",a: "record-full", k: "" },
                                    { t: "OCR 取字",   i: "scan-text",  a: "ocr",         k: "Ctrl+Alt+O" } ] },
                                { group: "导入与设置", items: [
                                    { t: "从剪贴板导入", i: "clipboard", a: "clipboard",     k: "" },
                                    { t: "贴图剪贴板",   i: "pin",       a: "pin-clipboard", k: "Ctrl+Alt+V" },
                                    { t: "设置",         i: "settings",  a: "__settings",    k: "Ctrl+Alt+," } ] }
                            ]
                            delegate: ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2

                                Item { implicitHeight: 14; Layout.fillWidth: true }   // 分组间距
                                Text {
                                    Layout.fillWidth: true
                                    Layout.leftMargin: 8
                                    text: modelData.group
                                    color: Theme.textTertiary
                                    font.pixelSize: 11; font.weight: Font.DemiBold
                                }
                                Repeater {
                                    model: modelData.items
                                    delegate: NavRow {
                                        Layout.fillWidth: true
                                        api: win.api
                                        label: modelData.t
                                        iconName: modelData.i
                                        shortcut: modelData.k
                                        onTriggered: {
                                            // 设置走 QML 覆盖层；其它项都交给控制器抓屏
                                            if (modelData.a === "__settings")
                                                win.pageView = "settings"
                                            else
                                                win.api.capture(modelData.a)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // ---------------------------------------------------- 中部内容
            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                color: Theme.surfaceBase

                ColumnLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 22
                    anchors.rightMargin: 22
                    anchors.topMargin: 16
                    spacing: 16

                    // ---- 标题 + 统计 ----
                    RowLayout {
                        Layout.fillWidth: true
                        Text {
                            text: "截图库"
                            color: Theme.textPrimary
                            font.pixelSize: 21; font.weight: Font.Bold
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: stats.total + " 条 · " + stats.mb.toFixed(1) + " MB"
                            color: Theme.textTertiary
                            font.pixelSize: 12
                        }
                    }

                    // ---- 搜索 / 筛选 ----
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 10

                        Rectangle {
                            Layout.fillWidth: true
                            height: 36
                            radius: Theme.radiusSm
                            color: Theme.surfaceInset
                            border.width: 1
                            border.color: searchField.activeFocus
                                          ? Theme.accentText : Theme.separatorDefault
                            Behavior on border.color { ColorAnimation { duration: 120 } }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 12; anchors.rightMargin: 10
                                spacing: 8
                                AppIcon { api: win.api; name: "search"; size: 15
                                          opacityScale: 0.5 }
                                TextField {
                                    id: searchField
                                    Layout.fillWidth: true
                                    placeholderText: "搜索文字、文件名、来源应用…"
                                    color: Theme.textPrimary
                                    placeholderTextColor: Theme.textTertiary
                                    font.pixelSize: 13
                                    background: Item {}
                                    selectByMouse: true
                                    onTextChanged: {
                                        win.searchText = text
                                        searchDebounce.restart()
                                    }
                                }
                            }
                        }

                        // 分段筛选
                        Rectangle {
                            height: 36
                            radius: Theme.radiusSm
                            color: Theme.surfaceInset
                            implicitWidth: segRow.implicitWidth + 6
                            Row {
                                id: segRow
                                anchors.centerIn: parent
                                spacing: 2
                                Repeater {
                                    model: [["", "全部"], ["region", "截图"],
                                            ["scroll", "长截图"], ["record", "录屏"],
                                            ["pin", "贴图"]]
                                    delegate: Rectangle {
                                        height: 30
                                        width: segLabel.implicitWidth + 22
                                        radius: 6
                                        color: win.kindFilter === modelData[0]
                                               ? Theme.surfaceRaised
                                               : (sma.containsMouse ? Theme.surfaceHover
                                                                    : "transparent")
                                        Behavior on color { ColorAnimation { duration: 110 } }
                                        Text {
                                            id: segLabel
                                            anchors.centerIn: parent
                                            text: modelData[1]
                                            color: win.kindFilter === modelData[0]
                                                   ? Theme.textPrimary : Theme.textSecondary
                                            font.pixelSize: 12
                                            font.weight: win.kindFilter === modelData[0]
                                                         ? Font.DemiBold : Font.Normal
                                        }
                                        MouseArea {
                                            id: sma
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: {
                                                win.kindFilter = modelData[0]
                                                win.reload()
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        IconButton {
                            objectName: "favoritesFilter"
                            api: win.api
                            iconName: checked ? "star-yellow" : "star-white"
                            iconSize: 22
                            tip: checked ? "显示全部" : "只看收藏"
                            checkable: true; checked: win.favoritesOnly
                            onClicked: {
                                win.favoritesOnly = !win.favoritesOnly
                                win.reload()
                            }
                        }
                        IconButton {
                            api: win.api; iconName: "check"; tip: "批量选择"
                            text: "批量"
                            checkable: true; checked: win.batchMode
                            onClicked: {
                                win.batchMode = !win.batchMode
                                if (!win.batchMode) win.checkedIds = []
                            }
                        }
                        IconButton { api: win.api; iconName: "refresh"; tip: "刷新"
                                     onClicked: win.reload() }
                    }

                    // ---- 卡片网格 / 空状态 ----
                    StackLayout {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        currentIndex: win.records.length > 0 ? 0
                                      : ((win.searchText !== "" || win.kindFilter !== ""
                                          || win.favoritesOnly) ? 2 : 1)

                        // 0 = 网格
                        GridView {
                            id: grid
                            clip: true
                            cellWidth: Math.floor(width / win.columns)
                            cellHeight: Math.floor(cellWidth * 0.625) + 76
                            leftMargin: 0; topMargin: 0
                            boundsBehavior: Flickable.StopAtBounds
                            model: win.records
                            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                            delegate: Item {
                                width: grid.cellWidth
                                height: grid.cellHeight
                                Card {
                                    id: card
                                    anchors.fill: parent
                                    anchors.margins: 8
                                    api: win.api
                                    item: modelData
                                    batchMode: win.batchMode
                                    checked: win.isChecked(modelData.id)
                                    selected: win.selectedId === modelData.id
                                    onToggled: win.toggleChecked(modelData.id)
                                    onActivated: {
                                        if (win.batchMode) win.toggleChecked(modelData.id)
                                        else win.selectedId =
                                             (win.selectedId === modelData.id ? -1 : modelData.id)
                                    }
                                    onFavoriteToggled: win.api.toggleFavorite(modelData.id)
                                    onAction: function (name) {
                                        if (name === "copy") win.api.copyMany([modelData.id])
                                        else if (name === "pin") win.api.pin(modelData.id)
                                        else if (name === "edit") win.api.openEditor(modelData.id)
                                        else if (name === "ocr") win.api.runOcr(modelData.id)
                                        else {
                                            // 「更多」：菜单从悬停操作条下方弹出
                                            win.selectedId = modelData.id
                                            cardMenu.openAt(modelData, card,
                                                            card.width - 40, 44)
                                        }
                                    }
                                    onContextRequested: function (x, y) {
                                        win.selectedId = modelData.id
                                        cardMenu.openAt(modelData, card, x, y)
                                    }
                                }
                            }
                        }

                        // 1 = 空库
                        EmptyState {
                            api: win.api
                            iconName: "region"
                            heading: "还没有截图"
                            hint: "按 Ctrl + Alt + A 开始第一次截图"
                            onAction: win.api.capture("region")
                        }

                        // 2 = 无结果
                        EmptyState {
                            api: win.api
                            iconName: "search"
                            heading: "没有找到「" + (win.searchText || "当前筛选") + "」"
                            hint: "试试更换关键词，或切换上面的类型筛选"
                            actionText: "清除筛选"
                            onAction: {
                                win.searchText = ""; win.kindFilter = ""
                                win.favoritesOnly = false; searchField.text = ""
                                win.reload()
                            }
                        }
                    }

                    // ---- 底部状态栏 / 批量操作条 ----
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 50
                        color: "transparent"
                        Rectangle {
                            anchors.top: parent.top; width: parent.width; height: 1
                            color: Theme.separatorDefault
                        }
                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 4
                            spacing: 10

                            Text {
                                visible: !win.batchMode
                                text: "共 " + stats.total + " 条 · 显示 " + records.length
                                      + " 条 · 占用 " + stats.mb.toFixed(1) + " MB"
                                color: Theme.textTertiary
                                font.pixelSize: 12
                            }
                            Text {
                                visible: win.batchMode
                                text: checkedIds.length > 0
                                      ? "已选择 " + checkedIds.length + " 项" : "选择要处理的记录"
                                color: Theme.textPrimary
                                font.pixelSize: 13; font.weight: Font.DemiBold
                            }
                            Item { Layout.fillWidth: true }

                            RowLayout {
                                visible: win.batchMode
                                spacing: 10
                                // 批量操作按钮必须用主题化组件：默认 Button 样式
                                // 在暗色主题下几乎不可见，用户以为「没有批量功能」
                                ThemedButton {
                                    text: win.allVisibleChecked ? "全不选" : "全选"
                                    enabled: win.records.length > 0
                                    onClicked: win.toggleCheckAll()
                                }
                                ThemedButton {
                                    text: "复制所选"
                                    enabled: win.checkedIds.length > 0
                                    onClicked: {
                                        win.api.copyMany(win.checkedIds)
                                        win.checkedIds = []
                                    }
                                }
                                ThemedButton {
                                    kind: "danger"
                                    text: "删除所选" + (win.checkedIds.length
                                                        ? "（" + win.checkedIds.length + "）" : "")
                                    enabled: win.checkedIds.length > 0
                                    onClicked: deleteDialog.open()
                                }
                                ThemedButton {
                                    text: "退出批量"
                                    onClicked: {
                                        win.batchMode = false
                                        win.checkedIds = []
                                    }
                                }
                            }
                            IconButton {
                                visible: !win.batchMode
                                api: win.api; iconName: "trash"; tip: "清空历史"
                                tint: Theme.textSecondary
                                onClicked: clearDialog.open()
                            }
                        }
                    }
                }
            }

            // ---------------------------------------------------- 右侧详情
            Rectangle {
                Layout.preferredWidth: win.selectedId >= 0 ? 320 : 0
                Layout.fillHeight: true
                color: Theme.surfaceRaised
                clip: true
                Behavior on Layout.preferredWidth {
                    NumberAnimation { duration: Theme.durationBaseMs !== undefined
                                                 ? Theme.durationBaseMs : 200
                                      easing.type: Easing.OutCubic }
                }
                Rectangle {
                    anchors.left: parent.left; width: 1; height: parent.height
                    color: Theme.separatorDefault
                }

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 12
                    visible: win.selectedId >= 0

                    RowLayout {
                        Layout.fillWidth: true
                        Text { text: "详情"; color: Theme.textPrimary
                               font.pixelSize: 15; font.weight: Font.DemiBold }
                        Item { Layout.fillWidth: true }
                        IconButton { api: win.api; iconName: "close"; tip: "收起"
                                     box: 28; iconSize: 14
                                     onClicked: win.selectedId = -1 }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 186
                        radius: Theme.radiusMd
                        color: Theme.surfaceInset
                        Image {
                            id: detailPreview
                            objectName: "detailPreview"
                            anchors.fill: parent
                            anchors.margins: 6
                            // 详情面板仅需预览尺寸，隐藏窗口时释放图片。
                            source: {
                                if (!win.visible) return ""
                                var r = win.selectedRecord()
                                if (!r) return ""
                                if (Screen.devicePixelRatio <= 1 && r.thumb) return r.thumb
                                return r.full || r.thumb
                            }
                            sourceSize: Qt.size(640, 384)
                            cache: false
                            fillMode: Image.PreserveAspectFit
                            asynchronous: true
                        }
                    }

                    GridLayout {
                        Layout.fillWidth: true
                        columns: 2
                        columnSpacing: 12; rowSpacing: 6
                        Repeater {
                            model: {
                                var r = win.selectedRecord()
                                if (!r) return []
                                return [["时间", r.exact], ["尺寸", r.size],
                                        ["类型", r.kindLabel],
                                        ["来源", r.sourceApp || "—"]]
                            }
                            delegate: Item {
                                Layout.fillWidth: true
                                implicitHeight: 20
                                RowLayout {
                                    anchors.fill: parent
                                    Text { text: modelData[0]; color: Theme.textTertiary
                                           font.pixelSize: 12
                                           Layout.preferredWidth: 38 }
                                    Text { text: modelData[1]; color: Theme.textPrimary
                                           font.pixelSize: 12
                                           elide: Text.ElideRight
                                           Layout.fillWidth: true }
                                }
                            }
                        }
                    }

                    Text { text: "识别文字"; color: Theme.textSecondary
                           font.pixelSize: 12; font.weight: Font.DemiBold }

                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 96
                        radius: Theme.radiusSm
                        color: Theme.surfaceInset
                        Flickable {
                            anchors.fill: parent; anchors.margins: 10
                            contentHeight: ocrText.implicitHeight
                            clip: true
                            Text {
                                id: ocrText
                                width: parent.width
                                color: Theme.textSecondary
                                font.pixelSize: 12
                                wrapMode: Text.Wrap
                                text: { var r = win.selectedRecord()
                                        return r ? (r.ocr || "（尚未识别文字）") : "" }
                            }
                        }
                    }

                    GridLayout {
                        Layout.fillWidth: true
                        columns: 2
                        columnSpacing: 8; rowSpacing: 8
                        Repeater {
                            model: [["复制", "copy", "copy"], ["贴图", "pin", "pin"],
                                    ["编辑", "pen", "edit"], ["取字", "scan-text", "ocr"],
                                    ["删除", "trash", "remove"]]
                            delegate: Rectangle {
                                Layout.fillWidth: true
                                height: 36
                                radius: Theme.radiusSm
                                // 危险操作用危险色描边，与其它动作一眼区分（对齐
                                // QWidget 版详情面板的删除按钮）
                                property bool isDanger: modelData[2] === "remove"
                                color: !dma.containsMouse ? Theme.surfaceInset
                                      : (isDanger ? Theme.semanticDangerTint
                                                  : Theme.surfaceHover)
                                border.width: 1
                                border.color: isDanger ? Theme.semanticDangerText
                                             : (dma.containsMouse ? Theme.accentText
                                                                  : Theme.separatorDefault)
                                Behavior on color { ColorAnimation { duration: 120 } }
                                RowLayout {
                                    anchors.centerIn: parent
                                    spacing: 6
                                    AppIcon { api: win.api; name: modelData[1]; size: 15 }
                                    Text {
                                        text: modelData[0]
                                        color: parent.parent.isDanger
                                               ? Theme.semanticDangerText : Theme.textPrimary
                                        font.pixelSize: 12
                                    }
                                }
                                MouseArea {
                                    id: dma
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: {
                                        var id = win.selectedId
                                        if (modelData[2] === "copy") win.api.copyMany([id])
                                        else if (modelData[2] === "pin") win.api.pin(id)
                                        else if (modelData[2] === "edit") win.api.openEditor(id)
                                        else if (modelData[2] === "ocr") win.api.runOcr(id)
                                        else if (modelData[2] === "remove" && id >= 0)
                                            recordDeleteDialog.open()
                                    }
                                }
                            }
                        }
                    }
                    Item { Layout.fillHeight: true }
                }
            }
        }
    }

    // ================================================================ 右键菜单
    Menu {
        id: cardMenu
        property int targetId: -1
        // host 是发事件的卡片 Item；坐标是卡片局部坐标。popup() 的 parent
        // 参数只接受 QQuickItem —— 传 Window 会抛 TypeError（被 QML 静默吞掉），
        // 右键/「更多」看起来"毫无反应"（用户报告的缺陷，探针实测复现）。
        // 这里换算成窗口坐标并在窗口边界内钳制，菜单贴着光标弹出且不会出窗。
        function openAt(record, host, x, y) {
            targetId = record.id
            var pos = host.mapToItem(win.contentItem, x, y)
            popup(win.contentItem,
                  Math.max(4, Math.min(pos.x, win.width - implicitWidth - 4)),
                  Math.max(4, Math.min(pos.y, win.height - implicitHeight - 4)))
        }
        // 默认样式是白底黑字，与全暗色主题格格不入（和 ThemedButton 同理）。
        // 注意不要覆盖 background：**自定义 background 会切断菜单按内容自适应
        // 宽度的逻辑**（implicitWidth 直接塌成 2px，只剩边框）。Basic 样式的
        // 菜单底色/文字/悬停高亮都从 palette 取色，全部指到主题令牌即可换肤。
        palette.window: Theme.surfaceOverlay
        palette.base: Theme.surfaceOverlay
        palette.button: Theme.surfaceOverlay
        palette.windowText: Theme.textPrimary
        palette.text: Theme.textPrimary
        palette.buttonText: Theme.textPrimary
        palette.highlight: Theme.surfaceHoverStrong
        palette.highlightedText: Theme.textPrimary

        MenuItem {
            text: "复制图像"
            onTriggered: win.api.copyMany([cardMenu.targetId])
        }
        MenuItem { text: "复制文件路径"
                   onTriggered: win.api.copyPath(cardMenu.targetId) }
        MenuSeparator {}
        MenuItem { text: "在编辑器中打开"
                   onTriggered: win.api.openEditor(cardMenu.targetId) }
        MenuItem { text: "贴到屏幕"
                   onTriggered: win.api.pin(cardMenu.targetId) }
        MenuItem { text: "提取文字"
                   onTriggered: win.api.runOcr(cardMenu.targetId) }
        MenuSeparator {}
        MenuItem { text: "收藏 / 取消收藏"
                   onTriggered: win.api.toggleFavorite(cardMenu.targetId) }
        MenuItem { text: "在文件管理器中显示"
                   onTriggered: win.api.reveal(cardMenu.targetId) }
        MenuSeparator {}
        MenuItem { text: "从历史中移除"
                   onTriggered: win.api.remove([cardMenu.targetId]) }
    }

    // ================================================================ 确认面板
    ThemedDialog {
        id: clearDialog
        title: "清空历史记录？"
        contentItem: ColumnLayout {
            spacing: 10
            Layout.leftMargin: 20; Layout.rightMargin: 20
            Text {
                Layout.fillWidth: true
                text: "删除截图库中的所有记录与文件。此操作无法恢复。"
                color: Theme.textSecondary
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
        }
        footer: RowLayout {
            spacing: 8
            Item { Layout.fillWidth: true }
            ThemedButton { text: "取消"; kind: "ghost"; onClicked: clearDialog.reject() }
            ThemedButton { text: "保留收藏与贴图"
                           onClicked: { clearDialog.close(); win.api.clearHistory("keep-favorites") } }
            ThemedButton { text: "全部删除"; kind: "danger"
                           onClicked: { clearDialog.close(); win.api.clearHistory("all") } }
        }
    }

    // 删除所选确认（此前是点「删除选中」直接删，误触代价太高）
    ThemedDialog {
        id: deleteDialog
        title: "删除所选记录？"
        contentItem: ColumnLayout {
            spacing: 10
            Text {
                Layout.fillWidth: true
                text: "将删除 " + win.checkedIds.length + " 条记录，"
                      + "对应的截图文件一并删除且无法恢复。"
                color: Theme.textSecondary
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
        }
        footer: RowLayout {
            spacing: 8
            Item { Layout.fillWidth: true }
            ThemedButton { text: "取消"; kind: "ghost"; onClicked: deleteDialog.reject() }
            ThemedButton { text: "删除"; kind: "danger"
                           onClicked: {
                               deleteDialog.close()
                               win.api.remove(win.checkedIds)
                               win.checkedIds = []
                           } }
        }
    }

    // 详情面板「删除」按钮的确认：删的是当前选中的那一条
    ThemedDialog {
        id: recordDeleteDialog
        title: "删除这条记录？"
        contentItem: ColumnLayout {
            spacing: 10
            Text {
                Layout.fillWidth: true
                text: "对应的截图/录屏文件会一并删除，此操作无法恢复。"
                color: Theme.textSecondary
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
        }
        footer: RowLayout {
            spacing: 8
            Item { Layout.fillWidth: true }
            ThemedButton { text: "取消"; kind: "ghost"
                           onClicked: recordDeleteDialog.reject() }
            ThemedButton { text: "删除"; kind: "danger"
                           onClicked: {
                               recordDeleteDialog.close()
                               win.api.remove([win.selectedId])
                               win.selectedId = -1
                           } }
        }
    }

    // ================================================================ 设置页（整窗覆盖）
    // 用覆盖层而不是把库页拆出去，是为了**一行都不动已经验证过的库页布局**。
    // active 为 false 时 Loader 不实例化，设置页的 100+ 个控件不会白白创建。
    Loader {
        id: settingsOverlay
        anchors.fill: parent
        z: 100
        active: win.pageView === "settings"
        sourceComponent: settingsComponent
    }

    Component {
        id: settingsComponent
        SettingsPage {
            api: win.api
            onCloseRequested: win.pageView = "library"
            onSaved: { win.toast("设置已保存"); win.reload() }
            Component.onCompleted: loadSpec()
        }
    }

    // ================================================================ Toast
    Rectangle {
        id: toastBox
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 78
        width: toastLabel.implicitWidth + 32
        height: 38
        radius: 19
        color: Theme.materialTint
        border.width: 1
        border.color: Theme.separatorOnMaterial
        opacity: win.toastText !== "" ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 180 } }
        Text {
            id: toastLabel
            anchors.centerIn: parent
            text: win.toastText
            color: Theme.textOnMaterialPrimary
            font.pixelSize: 13
        }
    }
}
