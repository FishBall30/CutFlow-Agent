"""Cloud Album Hybrid RAG engine (BM25 + Character/Word N-Gram Vector Cosine + RRF).

Handles both Chinese and English creative asset queries without requiring heavy
external embedding servers, while preserving the exact hybrid retrieval +
Reciprocal Rank Fusion + metadata pre-filtering architecture used in production.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Iterable

from .models import AspectRatio, AssetItem, MediaType

_WORD_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")


def tokenize_multilingual(text: str) -> list[str]:
    """Tokenizes mixed Chinese/English text into word tokens + Chinese bigrams."""
    raw = _WORD_RE.findall(text.lower())
    tokens: list[str] = list(raw)
    # Add Chinese character bigrams for phrase precision (e.g. "日落", "海边", "咖啡")
    cjk_chars = [tok for tok in raw if "\u4e00" <= tok <= "\u9fff"]
    for i in range(len(cjk_chars) - 1):
        tokens.append(cjk_chars[i] + cjk_chars[i + 1])
    return tokens


@dataclass
class RetrievalHit:
    """Single ranked retrieval hit with component scores for explainability."""

    asset: AssetItem
    rrf_score: float
    bm25_score: float
    vector_score: float


class CloudAlbumRAG:
    """In-memory hybrid retriever over cloud album assets."""

    def __init__(self, assets: Iterable[AssetItem] | None = None, k1: float = 1.5, b: float = 0.75) -> None:
        self._k1 = k1
        self._b = b
        self._assets: list[AssetItem] = []
        self._doc_tokens: list[list[str]] = []
        self._doc_tf: list[Counter[str]] = []
        self._df: Counter[str] = Counter()
        self._avgdl: float = 1.0
        self._tfidf_vecs: list[dict[str, float]] = []
        if assets:
            self.add_assets(assets)

    @property
    def assets(self) -> list[AssetItem]:
        return list(self._assets)

    def add_assets(self, assets: Iterable[AssetItem]) -> None:
        self._assets.extend(assets)
        self._rebuild_index()

    def _asset_text(self, asset: AssetItem) -> str:
        parts = [
            asset.title,
            asset.description,
            " ".join(asset.tags),
            " ".join(asset.color_palette),
            asset.media_type,
            asset.aspect_ratio,
        ]
        return " ".join(parts)

    def _rebuild_index(self) -> None:
        self._doc_tokens = [tokenize_multilingual(self._asset_text(a)) for a in self._assets]
        self._doc_tf = [Counter(toks) for toks in self._doc_tokens]
        self._df = Counter()
        for tf in self._doc_tf:
            for term in tf:
                self._df[term] += 1
        n_docs = max(1, len(self._assets))
        self._avgdl = sum(len(toks) for toks in self._doc_tokens) / n_docs if self._assets else 1.0

        self._tfidf_vecs = []
        for tf in self._doc_tf:
            vec: dict[str, float] = {}
            norm_sq = 0.0
            for term, count in tf.items():
                idf = math.log((n_docs + 1) / (self._df[term] + 1)) + 1.0
                weight = (1.0 + math.log(count)) * idf
                vec[term] = weight
                norm_sq += weight * weight
            norm = math.sqrt(norm_sq) or 1.0
            self._tfidf_vecs.append({k: v / norm for k, v in vec.items()})

    def _bm25(self, query_tokens: list[str], doc_idx: int) -> float:
        n_docs = len(self._assets)
        if n_docs == 0:
            return 0.0
        tf = self._doc_tf[doc_idx]
        dl = len(self._doc_tokens[doc_idx])
        score = 0.0
        for term in query_tokens:
            freq = tf.get(term, 0)
            if freq == 0:
                continue
            df = self._df.get(term, 0)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            denom = freq + self._k1 * (1.0 - self._b + self._b * dl / max(self._avgdl, 1e-6))
            score += idf * (freq * (self._k1 + 1.0) / denom)
        return score

    def _vector_cosine(self, query_tokens: list[str], doc_idx: int) -> float:
        n_docs = len(self._assets)
        if n_docs == 0 or not query_tokens:
            return 0.0
        q_tf = Counter(query_tokens)
        q_vec: dict[str, float] = {}
        norm_sq = 0.0
        for term, count in q_tf.items():
            idf = math.log((n_docs + 1) / (self._df.get(term, 0) + 1)) + 1.0
            w = (1.0 + math.log(count)) * idf
            q_vec[term] = w
            norm_sq += w * w
        norm = math.sqrt(norm_sq) or 1.0
        doc_vec = self._tfidf_vecs[doc_idx]
        dot = sum((w / norm) * doc_vec.get(term, 0.0) for term, w in q_vec.items())
        return dot

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        aspect_ratio: AspectRatio | None = None,
        media_type: MediaType | None = None,
        min_quality: float = 0.0,
        rrf_k: int = 60,
    ) -> list[RetrievalHit]:
        query_tokens = tokenize_multilingual(query)
        candidate_indices = [
            idx
            for idx, asset in enumerate(self._assets)
            if (aspect_ratio is None or asset.aspect_ratio == aspect_ratio)
            and (media_type is None or asset.media_type == media_type)
            and asset.quality_score >= min_quality
        ]
        if not candidate_indices:
            # Graceful fallback: relax aspect ratio filter if strict filter yields zero results
            candidate_indices = [
                idx
                for idx, asset in enumerate(self._assets)
                if (media_type is None or asset.media_type == media_type)
                and asset.quality_score >= min_quality
            ]

        bm25_scores = {idx: self._bm25(query_tokens, idx) for idx in candidate_indices}
        vec_scores = {idx: self._vector_cosine(query_tokens, idx) for idx in candidate_indices}

        bm25_ranked = sorted(candidate_indices, key=lambda i: bm25_scores[i], reverse=True)
        vec_ranked = sorted(candidate_indices, key=lambda i: vec_scores[i], reverse=True)

        bm25_rank = {idx: rank + 1 for rank, idx in enumerate(bm25_ranked)}
        vec_rank = {idx: rank + 1 for rank, idx in enumerate(vec_ranked)}

        hits: list[RetrievalHit] = []
        for idx in candidate_indices:
            # Combine lexical & vector rankings with RRF + small quality tie-breaker
            rrf = (1.0 / (rrf_k + bm25_rank[idx])) + (1.0 / (rrf_k + vec_rank[idx]))
            if bm25_scores[idx] == 0.0 and vec_scores[idx] == 0.0:
                rrf *= 0.1
            rrf += 0.002 * self._assets[idx].quality_score
            hits.append(
                RetrievalHit(
                    asset=self._assets[idx],
                    rrf_score=round(rrf, 6),
                    bm25_score=round(bm25_scores[idx], 4),
                    vector_score=round(vec_scores[idx], 4),
                )
            )

        hits.sort(key=lambda h: h.rrf_score, reverse=True)
        return hits[:top_k]


def build_default_cloud_album() -> CloudAlbumRAG:
    """Builds a realistic 16-asset cloud album covering CapCut / Jianying user scenarios."""
    catalog = [
        AssetItem(
            asset_id="album_001",
            title="海边日落逆光剪影",
            description="金黄色海边日落晚霞，海浪拍打沙滩，暖色调治愈旅行空镜",
            media_type="video",
            tags=["旅行", "海边", "日落", "治愈", "暖色调", "vlog", "travel", "sunset"],
            duration_ms=4200,
            aspect_ratio="9:16",
            color_palette=["#F59E0B", "#EA580C", "#1E293B"],
            uri="cloud://album/travel_sunset_01.mp4",
            quality_score=0.95,
        ),
        AssetItem(
            asset_id="album_002",
            title="咖啡馆拉花特写",
            description="清晨阳光洒在木桌上，手冲咖啡与拿铁拉花慢动作特写，胶片质感",
            media_type="video",
            tags=["咖啡", "探店", "胶片", "慢动作", "日常", "温暖", "coffee", "vlog"],
            duration_ms=3500,
            aspect_ratio="9:16",
            color_palette=["#92400E", "#FEF3C7", "#451A03"],
            uri="cloud://album/coffee_latte_02.mp4",
            quality_score=0.93,
        ),
        AssetItem(
            asset_id="album_003",
            title="都市霓虹夜景延时",
            description="城市立交桥车流光轨与赛博霓虹灯光延时摄影，强节奏卡点素材",
            media_type="video",
            tags=["城市", "夜景", "赛博", "卡点", "快节奏", "延时", "cyberpunk", "city"],
            duration_ms=3000,
            aspect_ratio="9:16",
            color_palette=["#06B6D4", "#9333EA", "#0F172A"],
            uri="cloud://album/city_neon_03.mp4",
            quality_score=0.94,
        ),
        AssetItem(
            asset_id="album_004",
            title="火锅沸腾美食近景",
            description="红油火锅咕嘟冒泡，毛肚肥牛下锅瞬间，高饱和食欲美食探店镜头",
            media_type="video",
            tags=["美食", "火锅", "探店", "吃播", "烟火气", "food", "hotpot"],
            duration_ms=3200,
            aspect_ratio="9:16",
            color_palette=["#DC2626", "#F97316", "#FEF08A"],
            uri="cloud://album/food_hotpot_04.mp4",
            quality_score=0.91,
        ),
        AssetItem(
            asset_id="album_005",
            title="无线降噪耳机产品棚拍",
            description="极简科技风黑色降噪耳机360度旋转特写，冷调金属光泽电商口播展示",
            media_type="video",
            tags=["产品", "电商", "数码", "耳机", "带货", "科技", "product", "tech"],
            duration_ms=3800,
            aspect_ratio="9:16",
            color_palette=["#111827", "#3B82F6", "#E5E7EB"],
            uri="cloud://album/product_headphone_05.mp4",
            quality_score=0.96,
        ),
        AssetItem(
            asset_id="album_006",
            title="校园林荫道毕业季",
            description="夏末梧桐树影与阳光穿过的教学楼走廊，青春怀旧校园回忆镜头",
            media_type="image",
            tags=["校园", "青春", "毕业", "治愈", "胶片", "campus", "memory"],
            duration_ms=3000,
            aspect_ratio="9:16",
            color_palette=["#16A34A", "#FDE047", "#F8FAFC"],
            uri="cloud://album/campus_tree_06.jpg",
            quality_score=0.89,
        ),
        AssetItem(
            asset_id="album_007",
            title="雪山公路自驾航拍",
            description="高原雪山与蜿蜒公路无人机横屏航拍，史诗感电影级风光大片",
            media_type="video",
            tags=["旅行", "雪山", "自驾", "航拍", "电影感", "横屏", "landscape", "drone"],
            duration_ms=5000,
            aspect_ratio="16:9",
            color_palette=["#0284C7", "#F1F5F9", "#334155"],
            uri="cloud://album/mountain_drone_07.mp4",
            quality_score=0.97,
        ),
        AssetItem(
            asset_id="album_008",
            title="橘猫窗台晒太阳",
            description="慵懒胖橘猫趴在阳光窗台打哈欠，萌宠搞笑日常治愈片段",
            media_type="video",
            tags=["萌宠", "猫咪", "搞笑", "治愈", "日常", "pet", "cat"],
            duration_ms=2800,
            aspect_ratio="9:16",
            color_palette=["#FB923C", "#FEF3C7", "#78350F"],
            uri="cloud://album/pet_cat_08.mp4",
            quality_score=0.92,
        ),
        AssetItem(
            asset_id="album_009",
            title="晨跑健身燃脂冲刺",
            description="清晨公园慢跑与力量训练高燃动感剪辑素材，节拍感强适合卡点",
            media_type="video",
            tags=["健身", "运动", "卡点", "燃脂", "快节奏", "励志", "fitness", "sport"],
            duration_ms=2600,
            aspect_ratio="9:16",
            color_palette=["#10B981", "#0F172A", "#FACC15"],
            uri="cloud://album/fitness_run_09.mp4",
            quality_score=0.90,
        ),
        AssetItem(
            asset_id="album_010",
            title="雨夜车窗氛围镜头",
            description="细雨打在车窗玻璃上折射城市暖光，情绪感文案书单配图素材",
            media_type="video",
            tags=["雨夜", "情绪", "文案", "氛围", "治愈", "胶片", "rain", "mood"],
            duration_ms=4000,
            aspect_ratio="9:16",
            color_palette=["#1E3A8A", "#F59E0B", "#0F172A"],
            uri="cloud://album/rain_window_10.mp4",
            quality_score=0.88,
        ),
        AssetItem(
            asset_id="album_011",
            title="国风茶室光影静物",
            description="青瓷茶具倾倒热茶水雾缭绕，东方美学静谧禅意镜头",
            media_type="image",
            tags=["国风", "茶道", "美学", "静物", "治愈", "古风", "tea", "aesthetic"],
            duration_ms=3500,
            aspect_ratio="16:9",
            color_palette=["#065F46", "#D6D3D1", "#292524"],
            uri="cloud://album/chinese_tea_11.jpg",
            quality_score=0.93,
        ),
        AssetItem(
            asset_id="album_012",
            title="烘焙可颂切开酥脆特写",
            description="金黄牛角包切开瞬间酥皮掉落，甜品探店与早餐 Vlog 必用镜头",
            media_type="video",
            tags=["美食", "烘焙", "甜品", "探店", "早餐", "温暖", "bakery", "food"],
            duration_ms=2800,
            aspect_ratio="1:1",
            color_palette=["#D97706", "#FEF3C7", "#78350F"],
            uri="cloud://album/bakery_croissant_12.mp4",
            quality_score=0.91,
        ),
        AssetItem(
            asset_id="album_013",
            title="海岛浮潜清澈蓝海",
            description="热带海岛阳光穿透清澈海底珊瑚与鱼群，夏日旅行度假 Vlog 片段",
            media_type="video",
            tags=["旅行", "海岛", "夏日", "海边", "度假", "vlog", "summer", "ocean"],
            duration_ms=3600,
            aspect_ratio="9:16",
            color_palette=["#0EA5E9", "#2DD4BF", "#F0F9FF"],
            uri="cloud://album/island_snorkel_13.mp4",
            quality_score=0.94,
        ),
        AssetItem(
            asset_id="album_014",
            title="护肤精华液滴管特写",
            description="微距镜头下透明精华液滴落水面激起涟漪，美妆护肤种草广告素材",
            media_type="video",
            tags=["美妆", "护肤", "种草", "电商", "微距", "高级感", "beauty", "product"],
            duration_ms=3100,
            aspect_ratio="9:16",
            color_palette=["#FBCFE8", "#FFFFFF", "#9D174D"],
            uri="cloud://album/skincare_drop_14.mp4",
            quality_score=0.95,
        ),
        AssetItem(
            asset_id="album_015",
            title="街舞卡点炫酷转场",
            description="地下车库灯光下街舞定格动作，强鼓点卡点短视频剪辑素材",
            media_type="video",
            tags=["街舞", "卡点", "快节奏", "转场", "潮流", "dance", "beat"],
            duration_ms=2200,
            aspect_ratio="9:16",
            color_palette=["#EC4899", "#6366F1", "#18181B"],
            uri="cloud://album/street_dance_15.mp4",
            quality_score=0.92,
        ),
        AssetItem(
            asset_id="album_016",
            title="桌面极客工作台搭建",
            description="机械键盘、双屏代码界面与暖色氛围灯，程序员科技博主横屏科普片头",
            media_type="video",
            tags=["科技", "程序员", "极客", "数码", "科普", "横屏", "coding", "setup"],
            duration_ms=4000,
            aspect_ratio="16:9",
            color_palette=["#1E293B", "#38BDF8", "#F59E0B"],
            uri="cloud://album/desk_setup_16.mp4",
            quality_score=0.93,
        ),
    ]
    return CloudAlbumRAG(catalog)
