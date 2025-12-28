from flask import Flask, jsonify, request
from flask_cors import CORS
import requests
import csv
import urllib3
import os
import time
import math
import json
import threading

# 忽略 SSL 警告
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

app = Flask(__name__)
# [修改] 允許所有來源跨域請求，解決 GitHub Pages 連線問題
CORS(app, resources={r"/*": {"origins": "*"}})

# --- 設定區 ---
P_ALERT_URL = "https://palert.earth.sinica.edu.tw/graphql/"
# 建議之後換成你自己的 API Key，以免額度不足
CWA_API_KEY = "CWA-60EAE949-1F62-4F2B-898A-0F0848328BDD" 
CWA_BASE_URL = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/"
CSV_FILE = "stations.csv"

# --- 參數 ---
VP = 6.1
VS = 3.6
TRIGGER_THRESHOLD = 15.0 # 真實觸發門檻 (gal)
RESET_TIME = 120         # 地震事件持續時間 (秒)

# --- 全域變數 ---
all_stations_list = []
station_dict = {} 

# 模擬狀態
sim_state = {
    "active": False,
    "start_time": 0,
    "lat": 24.0,
    "lon": 121.6,
    "magnitude": 0
}

# 真實地震狀態
real_event_state = {
    "active": False,
    "start_time": 0,
    "lat": 0,
    "lon": 0,
    "mag": 0,
    "max_pga": 0
}

# --- 1. 載入測站 ---
def load_stations():
    global all_stations_list, station_dict
    if not os.path.exists(CSV_FILE):
        print(f"警告: 找不到 {CSV_FILE}")
        return
    try:
        with open(CSV_FILE, mode='r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            temp = []
            temp_dict = {}
            for row in reader:
                if row['end_at'] == '9999-12-31':
                    try:
                        lat = float(row['lat'])
                        lon = float(row['lon'])
                        st = {'id': row['station'], 'name': row['locname'], 'area': row['area'], 'lat': lat, 'lon': lon}
                        temp.append(st)
                        temp_dict[row['station']] = st
                    except: continue
            all_stations_list = temp
            station_dict = temp_dict
            print(f"成功載入 {len(all_stations_list)} 個測站。")
    except Exception as e:
        print(f"CSV 讀取失敗: {e}")

load_stations()

def calculate_distance(lat1, lon1, lat2, lon2):
    R = 6371
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat/2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon/2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c

# --- 模擬數據生成 ---
def generate_simulation_data():
    current_time = time.time()
    elapsed = current_time - sim_state['start_time']
    fake_data_vals = {}
    
    p_dist = VP * elapsed
    s_dist = VS * elapsed
    
    for st_id, loc in station_dict.items():
        dist = calculate_distance(sim_state['lat'], sim_state['lon'], loc['lat'], loc['lon'])
        pga = 0.2
        if dist < s_dist:
            pga = (10**(sim_state['magnitude']*0.7)) / (dist**1.5 + 5) * 5
        elif dist < p_dist:
            pga = (10**(sim_state['magnitude']*0.5)) / (dist**1.8 + 5) * 2
        
        import random
        pga *= random.uniform(0.9, 1.1)
        if pga > 1500: pga = 1500
        fake_data_vals[st_id] = pga

    if elapsed > RESET_TIME:
        sim_state['active'] = False

    return fake_data_vals

# --- 真實地震偵測邏輯 ---
def detect_real_event(data_vals):
    global real_event_state
    current_time = time.time()
    
    max_pga = 0
    max_station_id = None
    
    for st_id, pga in data_vals.items():
        if pga > max_pga:
            max_pga = pga
            max_station_id = st_id
            
    if max_pga > TRIGGER_THRESHOLD:
        if not real_event_state['active']:
            print(f"!!! 真實地震觸發 !!! 站點: {max_station_id} PGA: {max_pga}")
            st_info = station_dict.get(max_station_id)
            if st_info:
                real_event_state['active'] = True
                real_event_state['start_time'] = current_time
                real_event_state['lat'] = st_info['lat']
                real_event_state['lon'] = st_info['lon']
                real_event_state['max_pga'] = max_pga
                real_event_state['mag'] = round(math.log10(max_pga) * 1.5 + 2.5, 1) 
        elif max_pga > real_event_state['max_pga']:
            real_event_state['max_pga'] = max_pga
            
    if real_event_state['active']:
        if (current_time - real_event_state['start_time']) > RESET_TIME:
            print("真實地震事件結束。")
            real_event_state['active'] = False
            real_event_state['max_pga'] = 0

# --- API 路由 ---

@app.route('/api/stations', methods=['GET'])
def get_static_stations():
    return jsonify(all_stations_list)

@app.route('/api/p-alert', methods=['GET'])
def get_p_alert_data():
    final_data_vals = {}
    response_info = None

    if sim_state['active']:
        final_data_vals = generate_simulation_data()
        response_info = {
            "active": True,
            "is_sim": True,
            "start_time": sim_state['start_time'],
            "lat": sim_state['lat'],
            "lon": sim_state['lon'],
            "mag": sim_state['magnitude']
        }
    else:
        try:
            payload = {
                "query": "query ($recordTime: Float, $type: Int, $token: String) {\n  realtimePGA(recordTime: $recordTime, type: $type, token: $token) {\n    dataVals\n    timestamp\n  }\n}",
                "variables": {"recordTime": 0, "token": "", "type": 0}
            }
            headers = {
                'Host': 'palert.earth.sinica.edu.tw',
                'Origin': 'https://palert.earth.sinica.edu.tw',
                'Referer': 'https://palert.earth.sinica.edu.tw/realtime',
                'User-Agent': 'Mozilla/5.0',
                'Content-Type': 'application/json'
            }
            r = requests.post(P_ALERT_URL, json=payload, headers=headers, timeout=5, verify=False)
            real_data = r.json()
            
            if 'data' in real_data and 'realtimePGA' in real_data['data']:
                final_data_vals = real_data['data']['realtimePGA']['dataVals']
                detect_real_event(final_data_vals)
                
                if real_event_state['active']:
                    response_info = {
                        "active": True,
                        "is_sim": False,
                        "start_time": real_event_state['start_time'],
                        "lat": real_event_state['lat'],
                        "lon": real_event_state['lon'],
                        "mag": real_event_state['mag']
                    }
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    return jsonify({
        "data": {
            "realtimePGA": {
                "dataVals": final_data_vals,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            }
        },
        "event_info": response_info
    })

@app.route('/api/reports', methods=['GET'])
def get_cwa_reports():
    datasets = [{"id": "E-A0015-001", "name": "顯著有感"}, {"id": "E-A0016-001", "name": "小區域"}]
    reports = []
    for ds in datasets:
        # 使用小寫 limit 參數
        url = f"{CWA_BASE_URL}{ds['id']}?Authorization={CWA_API_KEY}&format=json&limit=5"
        try:
            r = requests.get(url, timeout=10, verify=False)
            if r.status_code == 200:
                data = r.json()
                records = data.get('records', {})
                eq_list = records.get('Earthquake') or records.get('earthquake') or []
                for eq in eq_list:
                    info = eq['EarthquakeInfo']
                    img = eq.get('ReportImageURI')
                    if isinstance(img, list): img = img[0] if img else ""
                    reports.append({
                        "type": ds['name'], "time": info['OriginTime'], "mag": info['EarthquakeMagnitude']['MagnitudeValue'],
                        "depth": info['FocalDepth'], "location": info['Epicenter']['Location'],
                        "lat": info['Epicenter']['EpicenterLatitude'], "lon": info['Epicenter']['EpicenterLongitude'],
                        "img": img, "web": eq.get('Web', '')
                    })
        except: pass
    reports.sort(key=lambda x: x['time'], reverse=True)
    return jsonify(reports)

@app.route('/api/simulate/start', methods=['POST'])
def start_sim():
    data = request.json
    sim_state['active'] = True
    sim_state['start_time'] = time.time()
    sim_state['lat'] = data.get('lat', 24.0)
    sim_state['lon'] = data.get('lon', 121.6)
    sim_state['magnitude'] = data.get('mag', 6.5)
    return jsonify({"status": "Started"})

@app.route('/api/simulate/stop', methods=['POST'])
def stop_sim():
    sim_state['active'] = False
    return jsonify({"status": "Stopped"})

# [修改] 針對 Render 環境的啟動設定
if __name__ == '__main__':
    # 讀取環境變數中的 PORT，若沒有則使用 5000 (本地開發用)
    port = int(os.environ.get("PORT", 5000))
    # host 設為 0.0.0.0 以允許外部連線
    app.run(host='0.0.0.0', port=port)