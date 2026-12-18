// 历史记录卡片。规范 §10.4：缩略图有卡片表面、说明左对齐、悬停抬升、
// 选中是「洗色 + 2px 描边 + 勾选圆」，和悬停的「抬升」在视觉上必须能区分开。


import QtQuick
import SnapForge.Theme 1.0
import QtQuick.Controls
import QtQuick.Layouts
import "."

Rectangle {
    id: root
    property var api: null
    property var item: ({})
    property bool selected: false
    property bool batchMode: false
    property bool checked: false
    // 悬停状态用 HoverHandler（被动跟踪）：把背景点击区沉底后，指针悬停在
    // 悬停条/星标/勾选框这些**子控件**上时 MouseArea 的 containsMouse 会丢，
    // 悬停条会「刚碰到就消失」地闪烁 —— HoverHandler 不会被子 MouseArea 抢走。
    property bool hovered: rootHover.hovered
    signal activated()
    signal toggled()
    signal action(string name)
    signal favoriteToggled()
    signal contextRequested(real x, real y)

    radius: Theme.radiusLg
    color: selected ? Theme.surfaceSelected
         : (hovered ? Theme.surfaceRaised : "transparent")
    border.width: selected ? 2 : (hovered ? 1 : 1)
    border.color: selected ? Theme.accentText
                : (hovered ? Theme.separatorDefault : "transparent")
    Behavior on color { ColorAnimation { duration: 140 } }

    implicitHeight: thumb.height + captionRow.implicitHeight + metaRow.implicitHeight + 36

    HoverHandler { id: rootHover }

    // ---- 背景点击区：点卡片空白处 = 选中/批量切换 ----
    // **必须声明在 ColumnLayout 之前（沉底）**：QML 兄弟项后者在上，
    // 曾经它垫在最上层，把勾选框、星标、悬停操作条的点击全部吃掉 ——
    // 批量勾选和悬停操作条因此「有显示、点不动」（探针实测
    // click(勾选框) 只触发 activated，从不到 toggled）。
    // Text/Rectangle 不拦鼠标，所以空白处的点击仍会落到这里。
    MouseArea {
        id: ma
        anchors.fill: parent
        // hover 状态以 rootHover 为准（见上）；这里开 hoverEnabled 只为 cursorShape 生效
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        cursorShape: Qt.PointingHandCursor
        onClicked: function(mouse) {
            if (mouse.button === Qt.RightButton)
                root.contextRequested(mouse.x, mouse.y)
            else
                root.activated()
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 8
        spacing: 8

        // ---- 缩略图 ----
        Rectangle {
            id: thumb
            Layout.fillWidth: true
            Layout.preferredHeight: Math.round(root.width * 0.625)
            radius: Theme.radiusMd
            color: Theme.surfaceInset
            clip: true

            Image {
                id: thumbImage
                anchors.fill: parent
                anchors.margins: 4
                source: root.item.thumb || ""
                fillMode: Image.PreserveAspectFit
                asynchronous: true
                smooth: true
                scale: root.hovered && !root.selected ? 1.02 : 1.0
                Behavior on scale {
                    NumberAnimation { duration: Theme.durationFastMs !== undefined
                                                 ? Theme.durationFastMs : 160
                                      easing.type: Easing.OutCubic }
                }
                opacity: root.item.exists === false ? 0.25 : 1.0
            }

            // 原图丢失
            Text {
                anchors.centerIn: parent
                visible: root.item.exists === false
                text: "原图已丢失"
                color: Theme.textTertiary
                font.pixelSize: 12
            }

            // ---- 悬停操作条（规范 §10.5：从「得先知道有右键」变成「看得见」）----
            Rectangle {
                id: strip
                objectName: "hoverStrip"
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 8
                anchors.topMargin: parent.width < width + 48 ? 38 : 8
                height: 28
                width: stripRow.implicitWidth + 8
                radius: Theme.radiusSm
                color: Theme.materialTint
                border.width: 1
                border.color: Theme.separatorOnMaterial
                opacity: root.hovered ? 1 : 0
                visible: opacity > 0
                Behavior on opacity { NumberAnimation { duration: 130 } }

                Row {
                    id: stripRow
                    anchors.centerIn: parent
                    spacing: 2
                    Repeater {
                        model: [["copy", "复制"], ["pin", "贴图"],
                                ["pen", "编辑"], ["scan-text", "取字"], ["more", "更多"]]
                        delegate: Rectangle {
                            width: 26; height: 24; radius: 6
                            color: sma.containsMouse ? Theme.surfaceHoverStrong : "transparent"
                            AppIcon {
                                anchors.centerIn: parent
                                api: root.api
                                name: modelData[0]
                                size: 15
                                opacityScale: 0.92
                            }
                            MouseArea {
                                id: sma
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.action(modelData[0])
                            }
                        }
                    }
                }
            }

            // ---- 收藏星标 ----
            Rectangle {
                anchors.left: parent.left
                anchors.top: parent.top
                anchors.margins: 8
                width: 24; height: 24; radius: 12
                objectName: "favoriteBadge"
                color: Qt.rgba(0, 0, 0, fma.containsMouse ? 0.72 : 0.48)
                visible: root.item.favorite === true || root.hovered
                ToolTip.visible: fma.containsMouse
                ToolTip.text: root.item.favorite ? "取消收藏" : "收藏"
                ToolTip.delay: 450
                AppIcon {
                    objectName: "favoriteStar"
                    anchors.centerIn: parent
                    api: root.api
                    size: 21
                    name: root.item.favorite ? "star-yellow" : "star-white"
                }
                MouseArea {
                    id: fma
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.favoriteToggled()
                }
            }

            // ---- 选中勾选圆（非批量模式）----
            Rectangle {
                anchors.left: parent.left
                anchors.bottom: parent.bottom
                anchors.margins: 8
                width: 20; height: 20; radius: 10
                color: Theme.accentSolid
                visible: root.selected && !root.batchMode
                Text {
                    anchors.centerIn: parent
                    text: "✓"; color: Theme.accentOnSolid
                    font.pixelSize: 12; font.weight: Font.Bold
                }
            }

            // ---- 批量模式勾选框：始终可见、可直接点，勾选态实心 ----
            Rectangle {
                id: batchBox
                objectName: "batchBox"
                anchors.left: parent.left
                anchors.bottom: parent.bottom
                anchors.margins: 8
                width: 24; height: 24; radius: 12
                visible: root.batchMode
                color: root.checked ? Theme.accentSolid : Theme.surfaceOverlay
                border.width: root.checked ? 0 : 2
                border.color: root.checked ? Theme.accentSolid
                              : (boxMa.containsMouse ? Theme.textPrimary
                                                     : Theme.separatorStrong)
                Behavior on color { ColorAnimation { duration: 110 } }
                Text {
                    anchors.centerIn: parent
                    text: "✓"; color: Theme.accentOnSolid
                    font.pixelSize: 14; font.weight: Font.Bold
                    visible: root.checked
                }
                MouseArea {
                    id: boxMa
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.toggled()
                }
            }
        }

        // ---- 说明：左对齐，时间/尺寸用等宽数字（规范 §5.4）----
        Text {
            id: captionRow
            Layout.fillWidth: true
            text: (root.item.relative || "") + " · " + (root.item.size || "")
            color: Theme.textPrimary
            font.pixelSize: 12
            font.weight: Font.Medium
            elide: Text.ElideRight
            horizontalAlignment: Text.AlignLeft
            font.preferShaping: true
        }

        RowLayout {
            id: metaRow
            Layout.fillWidth: true
            spacing: 6

            Rectangle {
                radius: 4
                color: Theme.surfaceHover
                implicitWidth: kindText.implicitWidth + 12
                implicitHeight: 18
                Text {
                    id: kindText
                    anchors.centerIn: parent
                    text: root.item.kindLabel || ""
                    color: Theme.textSecondary
                    font.pixelSize: 11
                }
            }
            Text {
                Layout.fillWidth: true
                text: root.item.sourceApp || ""
                color: Theme.textTertiary
                font.pixelSize: 11
                elide: Text.ElideRight
            }
        }
    }
}
