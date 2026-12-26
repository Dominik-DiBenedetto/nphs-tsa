import time, json
from itertools import groupby
from operator import attrgetter

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import user_passes_test, login_required
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.db import transaction

from .models import AttendanceRecord
from authentication.views import is_officer
from authentication.models import Member, Strike
from django.contrib.auth.models import Group

OFFICER_ROLES = ["Sergeant-At-Arms", "Reporter", "Treasurer", "Secretary", "Vice President", "President"]
# Views
@login_required
def members_view(request):
    members = Member.objects.all()
    sorted_members = sorted(members, key=lambda member: member.name.split(" ")[len(member.name.split(" "))-1])
    return render(request, "members.html", {"members": sorted_members})

@user_passes_test(is_officer)
def delete_member(request):
    if request.method == "POST":
        n_num = request.POST.get('n_num')
        member = get_object_or_404(Member, username=n_num)
        if member: member.delete()

    return redirect("/members/")

@user_passes_test(is_officer)
def update_user(request):
    if request.method != "POST": return

    viewing_nnum = request.POST.get('viewing_nnum')
    viewing_user = get_object_or_404(Member, username=viewing_nnum)
    if not viewing_user: return redirect(f"/members/")

    n_num = request.POST.get('n_num').strip()
    name = request.POST.get('name').strip()
    password = request.POST.get('password').strip()
    role = request.POST.get("role").strip() or viewing_user.role
    if role == "null": role = viewing_user.role

    if role != viewing_user.role:
        officer_permissions_group, created = Group.objects.get_or_create(name='Officer')
        if role in OFFICER_ROLES: viewing_user.groups.add(officer_permissions_group)
        else: viewing_user.groups.remove(officer_permissions_group)

    viewing_user.username = n_num
    viewing_user.name = name
    viewing_user.role = role
    
    if password and password != "" and password != "null": viewing_user.set_password(password)

    viewing_user.save()
    return redirect(f"/members/{n_num}")

def view_member(request, n_num):
    member = get_object_or_404(Member, username=n_num)
    if not member: return redirect("/members/")

    participating_events = []
    participating_teams = member.teams.all()
    for team in participating_teams:
        event = team.event.first()
        is_captain = team.teammember_set.get(user=member).is_captain
        participating_events.append({"id": event.pk, "name": event.name, "team": f"Team {team.number}", "is_captain": is_captain})

    return render(request, "view_member.html", {"member": member, "events": participating_events, "strikes": member.strikes.all()})

def give_strike(request):
    if request.method != "POST": return

    member_nnum = request.POST.get("member_nnum")
    member = get_object_or_404(Member, username=member_nnum)
    reason = request.POST.get("reason")

    Strike.objects.create(member=member, reason=reason)
    member.strikesNum = member.strikesNum + 1
    member.save()

    return redirect(f"/members/{member_nnum}")

def remove_strike(request):
    if request.method != "POST": return

    member_nnum = request.POST.get("member_nnum")
    member = get_object_or_404(Member, username=member_nnum)
    strike_pk = request.POST.get("pk")
    strike = member.strikes.filter(pk=strike_pk)
    if strike:
        strike.delete()
        member.strikesNum = member.strikesNum - 1
        member.save()
    return redirect(f"/members/{member_nnum}")

def attendance_view(request):
    null_user_records = AttendanceRecord.objects.filter(user__isnull=True)

    for record in null_user_records:
        user = Member.objects.filter(username=record.n_number).first()
        if not user: continue

        record.user = user
        record.save()

    records = AttendanceRecord.objects.select_related('user').order_by('date')
    records_grouped_by_date = {
        date: list(group)
        for date, group in groupby(records, key=attrgetter('date'))
    }

    return render(request, "attendance.html", {"records": records_grouped_by_date})

@csrf_exempt
@user_passes_test(is_officer)
def scan_attendance_record(request):
    if request.method == "POST":
        try:
            raw_data = request.body.decode("utf-8")
            records_list = json.loads(raw_data)

            n_nums = [record.get("n_num") for record in records_list]
            user_objs = Member.objects.filter(username__in=n_nums)
            mapped_list = {user.username: user for user in user_objs}

            records = [AttendanceRecord(date=record.get("date"), n_number=record.get("n_num"), user=mapped_list.get(record.get("n_num"))) for record in records_list]
            if records: 
                with transaction.atomic(): AttendanceRecord.objects.bulk_create(records)

            return JsonResponse({'status': 'success'}, status=200)
        except json.JSONDecodeError:
            return JsonResponse({'error': 'Invalid data'}, status=400)
    return render(request, "scan_attendance.html", {})

@user_passes_test(is_officer)
@require_POST
def check_if_scan_processed(request):
    try:
        raw_data = request.body.decode("utf-8")
        records_list = json.loads(raw_data)
        print(records_list)

        first_record = records_list[0]
        if not AttendanceRecord.objects.filter(date=first_record.get("date"), n_number=first_record.get("n_num")).first():
            return JsonResponse({'error': 'Data was not previously loaded; do not clear local storage.'}, status=400)

        return JsonResponse({'status': 'Date was successfully loaded; you may clear local storage'}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid data'}, status=400)

def add_attendance_record(request):
    cached_date = ""
    if request.method == "POST":
        n_num, date = None, None
        if request.META.get("HTTP_SEC_FETCH_DEST", "") == "document": # form submission
            n_num = request.POST.get('n_num').upper()
            date = request.POST.get('date')
        else:
            data = json.loads(request.body)
            n_num = data.get('n_num').upper()
            date = data.get('date')

        cached_date = date

        if not n_num or not date: return render(request, "add_attendance_record.html")
        if "," in n_num:
            n_nums = [(not "N" in num and "N" + num or num) for num in n_num.split(",")]
            user_objs = Member.objects.filter(username__in=n_nums)
            mapped_list = {user.username: user for user in user_objs}
            records = [AttendanceRecord(date=date, n_number=username, user=mapped_list.get(username)) for username in n_nums]

            with transaction.atomic():
                AttendanceRecord.objects.bulk_create(records)
        else:
            if not "N" in n_num: n_num = "N" + n_num

            user_obj = Member.objects.filter(username=n_num).first() or None
            AttendanceRecord.objects.create(
                date = date,
                n_number = n_num,
                user = user_obj
            )

    return render(request, "add_attendance_record.html", {"date": cached_date})
    
def delete_record(request):
    if request.method != "POST": return redirect("/members/attendance/")

    date = request.POST.get("date")
    n_num = request.POST.get("n_num")
    
    record = AttendanceRecord.objects.filter(date=date, n_number=n_num).last()
    if not record: return

    record.delete()
    cache_buster = int(time.time())
    return JsonResponse({
        "redirect_url": f"/members/attendance/?v={cache_buster}"
    })

@user_passes_test(is_officer)
@require_POST
def tally_attendance_strikes(request):
    records = AttendanceRecord.objects.order_by("date")
    records_by_date = {
        str(category): list(items)
        for category, items in groupby(records, key=attrgetter("date"))
    }

    meeting_dates = records_by_date.keys()
    records_by_user = {}
    for record in AttendanceRecord.objects.all():
        n_num = record.n_number
        if len(n_num) != 7: continue

        if not records_by_user.get(n_num): records_by_user[n_num] = []
        records_by_user[n_num].append(str(record.date))

    strikes_to_give = []
    striked_users = set()
    for n_num, meetings in records_by_user.items():
        user = Member.objects.filter(username=n_num).first()
        if user is None: continue

        if len(meetings) < len(meeting_dates):
            for meeting in meeting_dates:
                if meeting in meetings: continue
                if Strike.objects.filter(reason=f"Missed meeting {meeting}", member=user, category="ATTENDANCE").exists(): continue
                user.strikesNum = user.strikesNum + 1
                strikes_to_give.append(Strike(reason=f"Missed meeting {meeting}", member=user, category="ATTENDANCE"))
        user.save()

    with transaction.atomic():
        Strike.objects.bulk_create(strikes_to_give)

    return HttpResponse(200)

@user_passes_test(is_officer)
@require_POST
def download_attendance_report(request):
    records = {}
    for record in AttendanceRecord.objects.all():
        n_num = record.n_number
        if not records.get(n_num): records[n_num] = []
        records[n_num].append(str(record.date))

    file_content = ""
    for n_num, record_list in records.items():
        file_content += f"{n_num} ({len(record_list)}) - {(', '.join(record_list))}\n" 
    response = HttpResponse(file_content, content_type='text/plain')
    response['Content-Disposition'] = 'attachment; filename="attendance_report.txt"'
    
    return response