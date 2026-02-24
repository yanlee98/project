# -*- coding: utf-8 -*-

import os
import json
import types
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
from tencentcloud.common import credential
from tencentcloud.common.profile.client_profile import ClientProfile
from tencentcloud.common.profile.http_profile import HttpProfile
from tencentcloud.common.exception.tencent_cloud_sdk_exception import TencentCloudSDKException
from tencentcloud.mps.v20190612 import mps_client, models
try:
    # 密钥信息从环境变量读取，需要提前在环境变量中设置 TENCENTCLOUD_SECRET_ID 和 TENCENTCLOUD_SECRET_KEY
    # 使用环境变量方式可以避免密钥硬编码在代码中，提高安全性
    # 生产环境建议使用更安全的密钥管理方案，如密钥管理系统(KMS)、容器密钥注入等
    # 请参见：https://cloud.tencent.com/document/product/1278/85305
    # 密钥可前往官网控制台 https://console.cloud.tencent.com/cam/capi 进行获取
    secret_id = os.getenv("TENCENTCLOUD_SECRET_ID")
    secret_key = os.getenv("TENCENTCLOUD_SECRET_KEY")
    if not secret_id or not secret_key:
        raise ValueError("请在 .env 或环境变量中设置 TENCENTCLOUD_SECRET_ID 和 TENCENTCLOUD_SECRET_KEY（可参考 .env.example）")
    cred = credential.Credential(secret_id, secret_key)
    # 使用临时密钥示例
    # cred = credential.Credential("SecretId", "SecretKey", "Token")
    # 实例化一个http选项，可选的，没有特殊需求可以跳过
    httpProfile = HttpProfile()
    httpProfile.endpoint = "mps.tencentcloudapi.com"

    # 实例化一个client选项，可选的，没有特殊需求可以跳过
    clientProfile = ClientProfile()
    clientProfile.httpProfile = httpProfile
    # 实例化要请求产品的client对象,clientProfile是可选的
    client = mps_client.MpsClient(cred, "ap-beijing", clientProfile)

    # 实例化一个请求对象,每个接口都会对应一个request对象
    req = models.CreateAigcImageTaskRequest()
    params = {
    "Prompt": "生成一张和参考图完全一样的图片。",
    "ModelName": "GEM",
    "ModelVersion": "3.0",
    "ExtraParameters": {
        "AspectRatio": "9:16",
        "Resolution": "1080P"
    },
    "ImageInfos": [
            {
                "ImageUrl": "https://aigc-output-image-1326893053.cos.ap-guangzhou.myqcloud.com/1307901228/2600021080-AigcImage-4fad98927f204676b04fa375a70d1a4b_0.png"
            },
        ],
    "OutputConfig": {
        "CosOutput": {
            "Bucket": "aigc-test-1307901228",
            "Region": "ap-beijing",
            "Dir": "images/"
        }
    }
}
    req.from_json_string(json.dumps(params))

    # 返回的resp是一个CreateAigcImageTaskResponse的实例，与请求对象对应
    resp = client.CreateAigcImageTask(req)
    # 输出json格式的字符串回包
    print(resp.to_json_string())

except TencentCloudSDKException as err:
    print(err)