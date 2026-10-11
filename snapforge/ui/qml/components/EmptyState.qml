// 空状态 / 无结果状态。空白界面最容易暴露「没做完」，所以必须显式设计。


import QtQuick
import SnapForge.Theme 1.0
import QtQuick.Controls
import QtQuick.Layouts
import "."

ColumnLayout {
    id: root
    property var api: null
    property string iconName: "region"
    property string heading: ""
    property string hint: ""
    property string actionText: "开始截图"
    signal action()

    spacing: 12
    Item { Layout.fillHeight: true }

    Rectangle {
        Layout.alignment: Qt.AlignHCenter
        width: 76; height: 76; radius: 22
        color: Theme.surfaceRaised
        border.width: 1
        border.color: Theme.separatorDefault
        AppIcon {
            anchors.centerIn: parent
            api: root.api
            name: root.iconName
            size: 32
            opacityScale: 0.45
        }
    }
    Text {
        Layout.alignment: Qt.AlignHCenter
        text: root.heading
        color: Theme.textPrimary
        font.pixelSize: Theme.typeTitle2Px
        font.weight: Font.DemiBold
    }
    Text {
        Layout.alignment: Qt.AlignHCenter
        text: root.hint
        color: Theme.textTertiary
        font.pixelSize: Theme.typeBodyPx
    }
    Item { implicitHeight: 4; Layout.fillWidth: true }
    IconButton {
        Layout.alignment: Qt.AlignHCenter
        api: root.api
        iconName: root.iconName === "search" ? "refresh" : "region"
        text: root.actionText
        primary: true
        box: 36
        onClicked: root.action()
    }
    Item { Layout.fillHeight: true }
    Item { Layout.fillHeight: true }
}
