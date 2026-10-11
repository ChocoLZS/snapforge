// 一行设置。按 kind 渲染不同控件 —— 整套设置界面由 settings_spec.py 的数据驱动，
// 这里只负责"把 kind 映射成控件"，不含任何业务判断。
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import SnapForge.Theme 1.0
import "."

Item {
    id: root
    property var api: null
    property var row: ({})
    property var value: undefined
    property bool dirty: false
    signal edited(string key, var value)

    implicitHeight: row.kind === "note" ? noteText.implicitHeight + 10 : Math.max(40, content.implicitHeight + 16)

    // ---- 说明行 ----
    Text {
        id: noteText
        visible: root.row.kind === "note"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.row.label || ""
        color: Theme.textTertiary
        font.pixelSize: Theme.typeCaptionPx
        wrapMode: Text.Wrap
    }

    RowLayout {
        id: content
        visible: root.row.kind !== "note"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        spacing: 12

        ColumnLayout {
            Layout.fillWidth: true
            Layout.maximumWidth: 320
            spacing: 2
            Text {
                text: root.row.label || ""
                color: Theme.textPrimary
                font.pixelSize: Theme.typeBodyPx
            }
            Text {
                visible: (root.row.hint || "") !== ""
                Layout.fillWidth: true
                text: root.row.hint || ""
                color: Theme.textTertiary
                font.pixelSize: Theme.typeCaptionPx
                wrapMode: Text.Wrap
            }
        }

        Item { Layout.fillWidth: true }

        // ---- switch ----
        Toggle {
            visible: root.row.kind === "switch"
            checked: root.value === true
            onToggled: function (v) { root.edited(root.row.key, v) }
        }

        // ---- combo ----
        ComboBox {
            id: combo
            visible: root.row.kind === "combo"
            Layout.preferredWidth: 220
            model: {
                var out = []
                var options = root.row.options || []
                for (var i = 0; i < options.length; i++) out.push(options[i].label)
                return out
            }
            currentIndex: {
                var options = root.row.options || []
                for (var i = 0; i < options.length; i++)
                    if (options[i].value === root.value) return i
                return 0
            }
            onActivated: function (index) {
                var options = root.row.options || []
                if (index >= 0 && index < options.length)
                    root.edited(root.row.key, options[index].value)
            }
        }

        // ---- slider ----
        RowLayout {
            visible: root.row.kind === "slider"
            spacing: 8
            Slider {
                id: slider
                Layout.preferredWidth: 160
                from: root.row.low !== undefined ? root.row.low : 0
                to: root.row.high !== undefined ? root.row.high : 100
                stepSize: root.row.step !== undefined ? root.row.step : 1
                value: typeof root.value === "number" ? root.value : from
                onMoved: root.edited(root.row.key, value)
            }
            Text {
                Layout.preferredWidth: 52
                text: Math.round(slider.value) + (root.row.suffix || "")
                color: Theme.textSecondary
                font.pixelSize: Theme.typeCaptionPx
                horizontalAlignment: Text.AlignRight
            }
        }

        // ---- number ----
        SpinBox {
            visible: root.row.kind === "number"
            Layout.preferredWidth: 140
            from: root.row.low !== undefined ? root.row.low : 0
            to: root.row.high !== undefined ? root.row.high : 9999
            value: typeof root.value === "number" ? Math.round(root.value) : from
            editable: true
            onValueModified: root.edited(root.row.key, value)
        }

        // ---- text ----
        TextField {
            visible: root.row.kind === "text"
            Layout.preferredWidth: 260
            text: root.value === undefined || root.value === null ? "" : String(root.value)
            placeholderText: root.row.hint || ""
            selectByMouse: true
            onEditingFinished: root.edited(root.row.key, text)
        }

        // ---- 目录 / 文件 ----
        RowLayout {
            visible: root.row.kind === "dir" || root.row.kind === "file"
            spacing: 6
            TextField {
                id: pathField
                Layout.preferredWidth: 220
                text: root.value === undefined || root.value === null ? "" : String(root.value)
                placeholderText: root.row.kind === "dir" ? "（默认目录）" : "（未选择）"
                selectByMouse: true
                onEditingFinished: root.edited(root.row.key, text)
            }
            IconButton {
                api: root.api
                iconName: "folder"
                tip: root.row.kind === "dir" ? "选择目录" : "选择文件"
                box: 30
                onClicked: {
                    var picked = root.row.kind === "dir"
                        ? root.api.pickDirectory(pathField.text)
                        : root.api.pickFile(pathField.text)
                    if (picked && picked !== pathField.text) {
                        pathField.text = picked
                        root.edited(root.row.key, picked)
                    }
                }
            }
        }

        // ---- 颜色 ----
        Rectangle {
            visible: root.row.kind === "color"
            width: 64; height: 26; radius: Theme.radiusSm
            color: root.value ? String(root.value) : "#FFFFFF"
            border.width: 1
            border.color: Theme.separatorStrong
            MouseArea {
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: {
                    var picked = root.api.pickColor(root.value ? String(root.value) : "#FFFFFF",
                                                    root.row.label || "选择颜色")
                    if (picked) root.edited(root.row.key, picked)
                }
            }
        }

        // ---- 快捷键 ----
        Rectangle {
            visible: root.row.kind === "hotkey"
            width: 190; height: 30; radius: Theme.radiusSm
            color: capturing ? Theme.accentTint : Theme.surfaceInset
            border.width: 1
            border.color: capturing ? Theme.accentText : Theme.separatorDefault

            property bool capturing: false
            property string buffer: ""

            Text {
                anchors.centerIn: parent
                text: hk.capturing ? (hk.buffer || "按下组合键…")
                                   : (root.value ? String(root.value) : "未设置")
                color: hk.capturing ? Theme.accentText
                     : (root.value ? Theme.textPrimary : Theme.textTertiary)
                font.pixelSize: Theme.typeCaptionPx
            }
            MouseArea {
                id: hk
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: { capturing = true; buffer = ""; forceActiveFocus() }
            }
            Keys.onPressed: function (event) {
                if (!hk.capturing) return
                event.accepted = true
                if (event.key === Qt.Key_Escape) { hk.capturing = false; return }
                if (event.key === Qt.Key_Backspace || event.key === Qt.Key_Delete) {
                    hk.capturing = false
                    root.edited(root.row.key, "")
                    return
                }
                var parts = []
                if (event.modifiers & Qt.ControlModifier) parts.push("Ctrl")
                if (event.modifiers & Qt.AltModifier) parts.push("Alt")
                if (event.modifiers & Qt.ShiftModifier) parts.push("Shift")
                if (event.modifiers & Qt.MetaModifier) parts.push("Super")
                var key = root.api.keyName(event.key)
                if (key) parts.push(key)
                if (parts.length >= 2) {           // 至少要有一个修饰键
                    hk.buffer = parts.join("+")
                    hk.capturing = false
                    root.edited(root.row.key, hk.buffer)
                } else {
                    hk.buffer = "需要修饰键"
                }
            }
            focus: capturing
        }
    }

    Rectangle {   // 行分隔线
        anchors.bottom: parent.bottom
        width: parent.width
        height: 1
        color: Theme.separatorHairline
        visible: root.row.kind !== "note"
    }
}
