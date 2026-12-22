#ifndef FRMCONFIGIPC_H
#define FRMCONFIGIPC_H

#include <QWidget>
#include <QStandardItemModel>
#include <functional>
#include <memory>

class DbDelegate;
class QTimer;

namespace Ui {
class frmConfigIpc;
}

class frmConfigIpc : public QWidget
{
    Q_OBJECT

public:
    explicit frmConfigIpc(QWidget *parent = 0);
    ~frmConfigIpc();

protected:
    void showEvent(QShowEvent *);
    void hideEvent(QHideEvent *);

private:
    Ui::frmConfigIpc *ui;

    // 数据模型+列名+列宽
    QStandardItemModel *model;
    QList<QString> columnNames;
    QList<int> columnWidths;

    // 自定义委托集合
    DbDelegate *d_cbox_nvrName;
    DbDelegate *d_cbox_ipcImage;

    // 场景数据缓存
    QMap<int, QString> m_sceneMap;  // scene_id -> scene_name
    int m_requestSeq = 0;

    // 识别算法子进程状态定时刷新
    QTimer *m_procRefreshTimer = nullptr;
    bool m_procRefreshing = false;

    // 加载数据
    void loadDataFromApi();
    void clearList();
    void refreshTable();
    void loadScenes(int seq);
    void loadIpcList(int seq);
    void onScenesLoaded(const QJsonObject &data);
    void onIpcDataLoaded(const QJsonArray &list);
    void onAllSavesCompleted(bool hasError);

    // 识别算法子进程管理
    int currentSelectedIpcId();
    void startProcess(int ipcId);
    void stopProcess(int ipcId);
    void restartProcess(int ipcId);
    void refreshProcessStatus();
    void applyProcessStatusList(const QJsonArray &list);
    void updateProcessRow(int row, const QJsonObject &obj);

private slots:
    // 初始化界面数据
    void initForm();
    // 初始化按钮图标
    void initIcon();
    // 初始化数据
    void initData();

    // 录像机名称改变和摄像机图片改变后需要重新更新委托数据
    void nvrNameChanged();
    void ipcImageChanged();

    // 添加单个设备和批量添加设备
    void addDevice(const QStringList &deviceInfo);
    void addDevices(const QList<QStringList> &deviceInfos);
    // 批量添加地址
    void addPlus(const QStringList &rtspMains, const QStringList &rtspSubs);

private slots:
    void on_btnAdd_clicked();
    void on_btnSave_clicked();
    void on_btnDelete_clicked();
    void on_btnReturn_clicked();
    void on_btnClear_clicked();

    void on_btnInput_clicked();
    void on_btnOutput_clicked();

    void dataout(quint8 type);
    void on_btnPrint_clicked();
    void on_btnXls_clicked();

    void on_btnPlus_clicked();
    void on_btnSearch_clicked();

    void onAlgorithmConfigClicked(int row);

    void on_btnProcStart_clicked();
    void on_btnProcStop_clicked();
    void on_btnProcRestart_clicked();
    void on_btnProcRefresh_clicked();
};

#endif // FRMCONFIGIPC_H
