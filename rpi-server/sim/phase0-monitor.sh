#!/bin/sh
# 0단계 부하 실측 중 RPi 기록(sudo 없이 읽기만). PC 에서: ssh <RPi> 'sh -s' < sim/phase0-monitor.sh > 기록.tsv
# 10초마다 한 줄: 시각, 전체 CPU us+sy(%), 홈캠 CPU(%), 홈캠 RSS(MB), 홈캠 최대 RSS(MB), available(MB), 온도, throttled
# (이 RPi 는 cgroup 메모리 회계가 꺼져 있어 MemoryPeak 대신 프로세스 RSS·VmHWM 을 본다)
echo "시각	전체CPU	홈캠CPU	RSS_MB	최대RSS_MB	available_MB	온도	throttled"
prev_ns=$(systemctl show homecam -p CPUUsageNSec --value)
prev_t=$(date +%s.%N)
while :; do
  cpu=$(vmstat 10 2 | tail -1 | awk '{print $13+$14}')
  now_ns=$(systemctl show homecam -p CPUUsageNSec --value)
  now_t=$(date +%s.%N)
  hc=$(awk -v a="$prev_ns" -v b="$now_ns" -v s="$prev_t" -v e="$now_t" 'BEGIN{printf "%.1f", (b-a)/((e-s)*1e9)*100}')
  prev_ns=$now_ns; prev_t=$now_t
  pid=$(systemctl show homecam -p MainPID --value)
  rss=$(awk '/VmRSS/{printf "%.1f", $2/1024}' /proc/$pid/status 2>/dev/null)
  hwm=$(awk '/VmHWM/{printf "%.1f", $2/1024}' /proc/$pid/status 2>/dev/null)
  avail=$(awk '/MemAvailable/{printf "%d", $2/1024}' /proc/meminfo)
  temp=$(vcgencmd measure_temp 2>/dev/null | cut -d= -f2)
  thr=$(vcgencmd get_throttled 2>/dev/null | cut -d= -f2)
  echo "$(date +%H:%M:%S)	$cpu	$hc	$rss	$hwm	$avail	$temp	$thr"
done
