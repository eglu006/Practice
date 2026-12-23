from pathlib import Path
import pandas as pd

file_name = Path(__file__).with_name("students.csv")
data = pd.read_csv(file_name, encoding="utf-8-sig")
data = data.sort_values(["ProcessInstanceId", "EventIndex"])

print("Загружено событий:", len(data))
print("Заявок:", data.ProcessInstanceId.nunique())

starts = data.loc[data.EventType == "task_created", ["TaskId", "Timestamp"]]
starts = starts.rename(columns={"Timestamp": "StartTime"})

closed = data[data.EventType == "task_completed"].copy()
closed = closed.merge(starts, on="TaskId", how="left")
closed["StartTime"] = pd.to_datetime(closed.StartTime, utc=True).dt.tz_convert("Europe/Moscow")
closed["EndTime"] = pd.to_datetime(closed.Timestamp, utc=True).dt.tz_convert("Europe/Moscow")
closed["Hours"] = (closed.EndTime - closed.StartTime).dt.total_seconds() / 3600

work_values = []
for start, end in zip(closed.StartTime, closed.EndTime):
    if pd.isna(start) or pd.isna(end) or end <= start:
        work_values.append(0.0)
        continue

    total = 0.0
    days = pd.date_range(start.normalize(), end.normalize(), freq="D")
    for day in days:
        if day.weekday() < 5:
            day_start = day + pd.Timedelta(hours=9)
            day_end = day + pd.Timedelta(hours=18)
            part_start = max(start, day_start)
            part_end = min(end, day_end)
            if part_end > part_start:
                total += (part_end - part_start).total_seconds() / 3600

    work_values.append(total)

closed["WorkHours"] = work_values

report_stages = ["Проверка заявки", "Согласование руководителем"]
medians = closed[closed.ActivityName.isin(report_stages)].groupby(["RequestType", "ActivityName"]).agg(CalendarMedian=("Hours", "median"), WorkMedian=("WorkHours", "median")).reset_index()
medians[["CalendarMedian", "WorkMedian"]] = medians[["CalendarMedian", "WorkMedian"]].round(2)

print("\nМедианы этапов:")
print(medians.to_string(index=False))

anomalies = []

process_info = data.drop_duplicates("ProcessInstanceId").set_index("ProcessInstanceId")
process_results = data[data.EventType == "process_completed"].set_index("ProcessInstanceId")
tasks_by_process = {process_id: group.sort_values("EventIndex") for process_id, group in closed.groupby("ProcessInstanceId")}

completed_ids = set(process_results.index)
print("\nЗаявки по типам:")
for request_type, group in process_info.groupby("RequestType"):
    total = len(group)
    completed = sum(process_id in completed_ids for process_id in group.index)
    opened = total - completed
    print(f"{request_type}: всего {total}, "f"завершено {completed}, открыто {opened}")

for process_id, process in process_info.iterrows():
    request_type = process.RequestType
    tasks = tasks_by_process.get(process_id, closed.iloc[0:0])
    task_names = set(tasks.ActivityName)

    if process_id in process_results.index:
        result = process_results.loc[process_id, "Result"]
    else:
        result = None

    manager = tasks[tasks.ActivityName == "Согласование руководителем"]
    check = tasks[tasks.ActivityName == "Проверка заявки"]
    budget = tasks[tasks.ActivityName == "Согласование бюджета"]
    legal = tasks[tasks.ActivityName == "Проверка договора"]
    exec = tasks[tasks.ActivityName == "Исполнение заявки"]

    if result == "fulfilled":
        required_stages = ["Проверка заявки", "Согласование руководителем", "Согласование бюджета", "Исполнение заявки"]
        if request_type == "contract":
            required_stages.append("Проверка договора")

        for stage in required_stages:
            if stage not in task_names:
                anomalies.append([process_id, "Отсутствие обязательного этапа", f"Заявка {request_type} завершена успешно без этапа «{stage}»."])

        accepted = manager[manager.Result == "accept"]

        if not accepted.empty and not budget.empty:
            if budget.EventIndex.min() < accepted.EventIndex.min():
                anomalies.append([process_id, "Нарушение последовательности этапов", "Бюджет проверен раньше согласования руководителем."])

        if not exec.empty and not budget.empty:
            if exec.EventIndex.min() < budget.EventIndex.min():
                anomalies.append([process_id, "Нарушение последовательности этапов", "Исполнение завершилось раньше проверки бюджета."])

        if not accepted.empty and not check.empty:
            if accepted.EventIndex.min() < check.EventIndex.min():
                anomalies.append([process_id, "Нарушение последовательности этапов", "Руководитель согласовал заявку до проверки специалистом."])

        if request_type == "contract" and not exec.empty and not legal.empty:
            if exec.EventIndex.min() < legal.EventIndex.min():
                anomalies.append([process_id, "Нарушение последовательности этапов", "Исполнение завершилось раньше проверки договора."])

        if request_type == "contract" and not budget.empty and not legal.empty:
            if legal.EventIndex.min() < budget.EventIndex.min():
                anomalies.append([process_id, "Нарушение последовательности этапов", "Юридическая проверка завершилась раньше согласования бюджета."])

    if result == "rejected" and not (manager.Result == "reject").any():
        anomalies.append([process_id, "Отказ без решения руководителя", "Процесс завершён с отказом, но отказ руководителя не найден."])

    if result == "fulfilled" and (manager.Result == "reject").any():
        anomalies.append([process_id, "Несовместимый итог", "Процесс завершён успешно, хотя был отказ руководителя."])

expected_roles = {"Проверка заявки": "specialist", "Согласование руководителем": "manager", "Согласование бюджета": "finance", "Проверка договора": "legal", "Исполнение заявки": "procurement", "Доработка заявки": "requester", "Внеплановая проверка": "auditor"}

closed["ExpectedRole"] = closed.ActivityName.map(expected_roles)
wrong_roles = closed[closed.ExpectedRole.notna() & (closed.Role != closed.ExpectedRole)]

for _, task in wrong_roles.iterrows():
    anomalies.append([task.ProcessInstanceId, "Несоответствие роли этапу", f"Этап «{task.ActivityName}» закрыт ролью {task.Role}, ожидалась {task.ExpectedRole}."])

for _, task in closed.iterrows():
    if pd.isna(task.StartTime):
        anomalies.append([task.ProcessInstanceId, "Нет создания задания", f"Для задания {task.TaskId} не найдено событие создания."])
    elif task.Hours < 0:
        anomalies.append([task.ProcessInstanceId, "Проблемы с порядоком времени", f"Задание {task.TaskId} закрыто раньше создания."])

for process_id, tasks in tasks_by_process.items():
    request_type = process_info.loc[process_id, "RequestType"]
    result = process_results.loc[process_id, "Result"] if process_id in process_results.index else None
    revisions = tasks[tasks.ActivityName == "Доработка заявки"]
    checks = tasks[tasks.ActivityName == "Проверка заявки"]
    manager_returns = tasks[(tasks.ActivityName == "Согласование руководителем") & (tasks.Result == "return")]
    audits = tasks[tasks.ActivityName == "Внеплановая проверка"]

    if result is not None:
            expected_route = ["Доработка заявки", "Проверка заявки", "Согласование руководителем"]
    
            for _, returned in manager_returns.iterrows():
                later_tasks = tasks[tasks.EventIndex > returned.EventIndex].sort_values("EventIndex")
            
                if later_tasks.empty or later_tasks.ActivityName.iloc[0] != "Доработка заявки":
                    anomalies.append([process_id, "Нарушение маршрута возврата", f"После возврата руководителя (событие {returned.EventIndex}) первым должно следовать завершение доработки."])
                    continue
    
                route_names = later_tasks[later_tasks.ActivityName.isin(expected_route)].ActivityName.tolist()
    
                if route_names[:3] != expected_route:
                    anomalies.append([process_id, "Нарушение маршрута возврата", f"После возврата руководителя (событие {returned.EventIndex}) нарушена последовательность: доработка, повторная проверка и согласование руководителем."])

    if not audits.empty:
        anomalies.append([process_id, "Внеплановая проверка", "Есть внеплановая проверка; нужно проверить её основание."])

for (request_type, stage), group in closed.groupby(["RequestType", "ActivityName"]):
    if len(group) < 20:
        continue

    limit = group.WorkHours.quantile(0.99)
    too_long = group[group.WorkHours > limit]

    for _, task in too_long.iterrows():
        anomalies.append([task.ProcessInstanceId, "Длительное задание", f"Этап «{stage}» длился {task.WorkHours:.1f} рабочих ч; p99 для типа заявки {request_type} и этапа «{stage}» составляет {limit:.1f} рабочих ч."])

result = pd.DataFrame(anomalies, columns=["ProcessInstanceId", "AnomalyType", "Explanation"])
result = result.drop_duplicates().sort_values(["ProcessInstanceId", "AnomalyType"])
result.to_csv("anomalies.csv", index=False, encoding="utf-8")

print("\nАномалии по типам:")
print(result.AnomalyType.value_counts())
print("Всего аномалий:", len(result))
print("Процессов с аномалиями:", result.ProcessInstanceId.nunique())