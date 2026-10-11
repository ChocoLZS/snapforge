// 左侧导航条目：图标 + 标题 + 右对齐快捷键。悬停用 surface.hover + text.primary
// （不是「强调色底 + 强调色字」—— 后者对比度只有 4.41:1，不达 AA）。


import QtQuick
import SnapForge.Theme 1.0
import QtQuick.Controls
import QtQuick.Layouts
import "."

Rectangle {
    id: root
    property var api: null
    property string label: ""
    property string iconName: ""
    property string shortcut: ""
    property bool highlighted: false
    signal triggered()

    height: 32
    radius: Theme.radiusSm
    color: highlighted ? Theme.accentTint
         : (ma.containsMouse ? Theme.surfaceHover
            : (ma.pressed ? Theme.surfaceHoverStrong : "transparent"))
    Behavior on color { ColorAnimation { duration: 110 } }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 8
        anchors.rightMargin: 8
        spacing: 8

        AppIcon {
            api: root.api
            name: root.iconName
            size: 15
            opacityScale: (root.highlighted || ma.containsMouse) ? 1.0 : 0.72
        }
        Text {
            Layout.fillWidth: true
            text: root.label
            color: (root.highlighted || ma.containsMouse)
                   ? Theme.textPrimary : Theme.textSecondary
            font.pixelSize: Theme.typeBodyPx
            elide: Text.ElideRight
            Behavior on color { ColorAnimation { duration: 110 } }
        }
        Text {
            visible: root.shortcut !== ""
            text: root.shortcut
                .replace("Ctrl+Alt+", "⌃⌥").replace("Ctrl+", "⌃")
            color: Theme.textQuaternary
            font.pixelSize: Theme.typeCaptionPx
        }
    }
    MouseArea {
        id: ma
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.triggered()
    }
}
