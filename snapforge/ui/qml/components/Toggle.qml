// 动画开关。QML 的 Switch 默认样式与我们的设计语言差得远，所以自绘：
// 轨道 + 滑块，两段式颜色过渡，140ms 缓动（规范 §7.2 的 micо 时长）。
import QtQuick
import SnapForge.Theme 1.0

Item {
    id: root
    property bool checked: false
    property bool enabled: true
    signal toggled(bool value)

    implicitWidth: 40
    implicitHeight: 22
    opacity: enabled ? 1.0 : 0.4

    Rectangle {
        id: track
        anchors.fill: parent
        radius: height / 2
        // 白字压 accent.text 只有 2.70:1，实心填充必须用 accent.solid
        color: root.checked ? Theme.accentSolid : Theme.surfaceInset
        border.width: root.checked ? 0 : 1
        border.color: Theme.separatorStrong
        Behavior on color { ColorAnimation { duration: 140 } }

        Rectangle {
            id: knob
            width: 16; height: 16
            radius: 8
            color: "#FFFFFF"
            y: (parent.height - height) / 2
            x: root.checked ? parent.width - width - 3 : 3
            Behavior on x {
                NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
            }
        }
    }
    MouseArea {
        anchors.fill: parent
        enabled: root.enabled
        cursorShape: Qt.PointingHandCursor
        onClicked: root.toggled(!root.checked)
    }
}
