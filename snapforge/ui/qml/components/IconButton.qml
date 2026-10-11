// 圆角图标按钮：悬停抬升、选中洗色、可选 checkable。


import QtQuick
import SnapForge.Theme 1.0
import QtQuick.Controls
import QtQuick.Layouts
import "."

Rectangle {
    id: root
    property var api: null
    property string iconName: ""
    property string tip: ""
    property bool checkable: false
    property bool checked: false
    property int box: 34
    property int iconSize: 17
    property color tint: Theme.textSecondary
    property bool primary: false          // 主按钮：实心强调色 + 白字/白图标
    property string text: ""
    signal clicked()

    implicitWidth: text !== "" ? content.implicitWidth + 28 : box
    height: box
    radius: Theme.radiusSm
    // 白字压 accent.text 只有 2.70:1，实心填充必须用 accent.solid（4.92:1）
    color: primary ? (ma.containsMouse ? Theme.accentSolidHover : Theme.accentSolid)
         : checked ? Theme.accentTint
         : (ma.containsMouse ? Theme.surfaceHover : "transparent")
    border.width: (!primary && checked) ? 1 : 0
    border.color: Theme.accentTintStrong
    Behavior on color { ColorAnimation { duration: 120 } }

    Row {
        id: content
        anchors.centerIn: parent
        spacing: 6
        AppIcon {
            anchors.verticalCenter: parent.verticalCenter
            api: root.api
            name: root.iconName
            size: root.iconSize
            opacityScale: root.primary ? 1.0 : (root.enabled ? 1.0 : 0.35)
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            visible: root.text !== ""
            text: root.text
            color: root.primary ? Theme.accentOnSolid : Theme.textPrimary
            font.pixelSize: Theme.typeBodyPx
            font.weight: root.primary ? Font.DemiBold : Font.Normal
        }
    }
    MouseArea {
        id: ma
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.clicked()
    }
    ToolTip.visible: root.tip !== "" && ma.containsMouse
    ToolTip.text: root.tip
    ToolTip.delay: 450
}
