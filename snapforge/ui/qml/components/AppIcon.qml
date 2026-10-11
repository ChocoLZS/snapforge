// 图标：SVG 由 Python 侧渲染成 data-URI。
// 为什么不直接在 QML 里写 SVG？因为 snapforge/ui/icons.py 里已经有 48 个图标了，
// 再抄一份必然漂移；而且 QML 的 Image 改不了 SVG 的描边色，只能让 Python 生成。


import QtQuick
import SnapForge.Theme 1.0

Item {
    id: root
    property var api: null
    property string name: ""
    property int size: 18
    property real opacityScale: 1.0
    implicitWidth: size
    implicitHeight: size
    // 2x 采样：dpr=1.5/2 的屏幕上按 1x 采样会明显发糊
    readonly property int sample: Math.max(32, size * 2)

    Image {
        anchors.fill: parent
        source: root.api ? root.api.iconDataUri(root.name) : ""
        sourceSize.width: root.sample
        sourceSize.height: root.sample
        fillMode: Image.PreserveAspectFit
        smooth: true
        opacity: root.opacityScale
    }
}
