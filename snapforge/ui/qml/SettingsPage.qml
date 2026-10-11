// 设置页 —— 完全由 snapforge/ui/settings_spec.py 的数据驱动。
//
// 这里**不含任何业务判断**：不硬编码有哪些分类、哪些设置项、什么取值范围，
// 只做一件事 —— 把 row.kind 映射成控件（switch/combo/slider/number/text/dir/
// color/hotkey/note）。要加一个设置项，改 settings_spec.py 一行即可，
// 两边不会漂移（tests/test_settings_spec.py 双向校验）。

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import SnapForge.Theme 1.0
import "components"

Item {
    id: page
    property var api: null
    property var spec: []
    property var draft: ({})          // 未保存的改动
    property string category: "general"
    property int dirtyCount: 0
    property var hotkeys: []

    signal closeRequested()
    signal saved()

    function loadSpec() {
        spec = api.settingsSpec()
        draft = {}
        dirtyCount = 0
        if (spec.length > 0) selectCategory(spec[0].key)
    }
    function selectCategory(key) {
        category = key
        currentSections = sectionsFor(key)
    }
    function sectionsFor(key) {
        for (var i = 0; i < spec.length; i++)
            if (spec[i].key === key) return spec[i].sections
        return []
    }
    function currentCategory() {
        for (var i = 0; i < spec.length; i++)
            if (spec[i].key === page.category) return spec[i]
        return ({title: "", icon: "settings", sections: []})
    }
    function valueOf(row) {
        if (row.key in draft) return draft[row.key]
        return api.settingValue(row.key)
    }
    function edit(key, value) {
        var next = {}
        for (var k in draft) next[k] = draft[k]
        next[key] = value
        draft = next
        dirtyCount = Object.keys(next).length
    }
    function save() {
        if (dirtyCount === 0) { closeRequested(); return }
        if (api.applySettings(draft)) { draft = {}; dirtyCount = 0; saved() }
    }
    function discard() { draft = {}; dirtyCount = 0; reload() }
    function reload() {
        // 丢弃草稿后要重新取值 —— QML 不会因为外部改了配置就自动刷新绑定
        var token = draft; draft = token; draft = {}
        spec = api.settingsSpec()
    }

    property var currentSections: []

    Connections {
        target: page.api
        function onChanged() { page.reload() }
    }

    // 必须显式铺一层不透明底色：这一页是作为**覆盖层**盖在库页上的，
    // 而 Item 默认透明 —— 不加这层就会看到底下的截图库透上来。
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0.0; color: Theme.surfaceCanvas }
            GradientStop { position: 1.0; color: Theme.surfaceBase }
        }
    }

    RowLayout {
        anchors.fill: parent
        spacing: 0

        // ================================================== 左侧分类
        Rectangle {
            Layout.preferredWidth: 210
            Layout.fillHeight: true
            color: Theme.surfaceCanvas
            Rectangle {
                anchors.right: parent.right; width: 1; height: parent.height
                color: Theme.separatorDefault
            }
            ListView {
                id: categoryList
                anchors.fill: parent
                anchors.margins: 10
                clip: true
                model: page.spec
                spacing: 2
                delegate: NavRow {
                    width: categoryList.width
                    api: page.api
                    label: modelData.title
                    iconName: modelData.icon
                    highlighted: page.category === modelData.key
                    onTriggered: page.selectCategory(modelData.key)
                }
            }
        }

        // ================================================== 右侧表单
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 0

            // ---- 顶栏 ----
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 56
                color: "transparent"
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 24
                    anchors.rightMargin: 20
                    spacing: 12

                    AppIcon { api: page.api; name: page.currentCategory().icon; size: 18
                              opacityScale: 0.8 }
                    Text {
                        text: page.currentCategory().title
                        color: Theme.textPrimary
                        font.pixelSize: Theme.typeTitle2Px
                        font.weight: Font.DemiBold
                    }
                    Item { Layout.fillWidth: true }

                    Text {
                        visible: page.dirtyCount > 0
                        text: page.dirtyCount + " 项未保存"
                        color: Theme.textTertiary
                        font.pixelSize: Theme.typeCaptionPx
                    }
                    IconButton {
                        api: page.api
                        iconName: "refresh"
                        tip: "恢复默认快捷键"
                        visible: page.category === "hotkeys"
                        onClicked: page.api.resetHotkeys()
                    }
                    IconButton {
                        api: page.api
                        iconName: "close"
                        tip: "关闭设置"
                        onClicked: page.closeRequested()
                    }
                }
                Rectangle {
                    anchors.bottom: parent.bottom; width: parent.width; height: 1
                    color: Theme.separatorHairline
                }
            }

            // ---- 表单内容 ----
            ScrollView {
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                contentWidth: availableWidth
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

                ColumnLayout {
                    width: parent.width - 48
                    x: 24
                    spacing: 18

                    Item { implicitHeight: 6; Layout.fillWidth: true }

                    Repeater {
                        model: page.currentSections
                        delegate: ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 8

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Text {
                                    text: modelData.title
                                    color: Theme.textSecondary
                                    font.pixelSize: Theme.typeCaptionPx
                                    font.weight: Font.DemiBold
                                    font.letterSpacing: 0.6
                                }
                                Item { Layout.fillWidth: true }
                            }

                            Rectangle {
                                Layout.fillWidth: true
                                implicitHeight: rowsColumn.implicitHeight + 8
                                radius: Theme.radiusLg
                                color: Theme.surfaceRaised
                                border.width: 1
                                border.color: Theme.separatorHairline

                                ColumnLayout {
                                    id: rowsColumn
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    anchors.leftMargin: 16
                                    anchors.rightMargin: 16
                                    spacing: 0

                                    Repeater {
                                        model: modelData.rows
                                        delegate: SettingRow {
                                            Layout.fillWidth: true
                                            api: page.api
                                            row: modelData
                                            value: page.valueOf(modelData)
                                            dirty: modelData.key in page.draft
                                            onEdited: function (key, value) {
                                                if (String(key).indexOf("hotkey.") === 0) {
                                                    page.api.setHotkey(String(key).slice(7), value)
                                                    page.reload()
                                                } else {
                                                    page.edit(key, value)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    Item { implicitHeight: 12; Layout.fillWidth: true }
                }
            }

            // ---- 底部操作条 ----
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 56
                color: Theme.surfaceBase
                Rectangle {
                    anchors.top: parent.top; width: parent.width; height: 1
                    color: Theme.separatorDefault
                }
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 24
                    anchors.rightMargin: 20
                    spacing: 10
                    Item { Layout.fillWidth: true }
                    IconButton {
                        api: page.api
                        iconName: "folder"
                        text: "打开配置目录"
                        tint: Theme.textSecondary
                        onClicked: page.api.openConfigFolder()
                    }
                    IconButton {
                        api: page.api
                        iconName: "undo"
                        text: "放弃改动"
                        tint: Theme.textSecondary
                        onClicked: page.discard()
                    }
                    IconButton {
                        api: page.api
                        iconName: "check"
                        text: page.dirtyCount > 0 ? "保存 " + page.dirtyCount + " 项" : "完成"
                        primary: true
                        onClicked: page.save()
                    }
                }
            }
        }
    }
}
