"""Research-backed request candidates, not a sales ranking or live inventory."""
SOURCES = {
    'limits': {'title': '许昌时刻转载：历史限购商品清单', 'url': 'https://www.sohu.com/a/835259461_675008', 'date': '2024-12-11'},
    'fresh': {'title': '生鲜与烘焙推荐清单（公开检索摘要）', 'url': 'https://www.sohu.com/a/943616449_121123770', 'date': '2025-10-14'},
    'weibo': {'title': '微博：各类好物推荐（公开检索摘要）', 'url': 'https://weibo.com/2/detail/5335800298342357', 'date': None},
    'yicai': {'title': '第一财经：代购商品与线上商城调查', 'url': 'https://www.yicai.com/news/102400617.html', 'date': '2024-12-13'},
    'maigoo': {'title': '买购：选购推荐（非销量榜）', 'url': 'https://www.maigoo.com/top/443631.html', 'date': None},
    'report': {'title': '媒体走访：代购需求与商品', 'url': 'https://finance.sina.com.cn/roll/2024-12-12/doc-inczffqi2844627.shtml', 'date': '2024-12-12'},
    'food': {'title': 'FoodTalks：自营商品与代购采访', 'url': 'https://www.foodtalks.cn/news/59372', 'date': None},
    'smzdm': {'title': '什么值得买：购物推荐清单', 'url': 'https://post.smzdm.com/p/a7g50erd/', 'date': None},
    'cake': {'title': '36氪：自营烘焙与食品报道', 'url': 'https://www.36kr.com/p/3285315571442560', 'date': None},
    'douyin_clean': {'title': '抖音：果蔬餐具净推荐', 'url': 'https://www.douyin.com/video/7673771023482139878', 'date': '2026-08-14'},
    'douyin_oil': {'title': '抖音：低芥酸菜籽油推荐', 'url': 'https://www.douyin.com/video/7689387234713524590', 'date': '2026-09-25'},
    'douyin_oat': {'title': '抖音：燕麦片推荐', 'url': 'https://www.douyin.com/video/7676545883371348297', 'date': None},
    'douyin_cloth': {'title': '抖音：购物分享与清洁布评论', 'url': 'https://www.douyin.com/video/7595520879153914089', 'date': '2026-01-15'},
    'tea': {'title': '什么值得买：茶叶品类观察', 'url': 'https://post.smzdm.com/p/axkpom22/', 'date': None},
}
# Each row has a source naming the item; series-level items require specification confirmation.
GROUPS = [
 ('零食点心', '常温', [
  ('DL坚果燕麦脆','limits'),('DL草莓燕麦脆','limits'),('DL酸奶燕麦脆','limits'),
  ('DL鳕鱼干','limits'),('DL海鳗干','limits'),('DL肉脯','limits'),('DL夹心海苔卷','limits'),
  ('DL海苔酥脆松','weibo'),('DL琪玛酥','weibo'),('金丝馓子','weibo'),
  ('卡奇粗粮脆锅巴','weibo'),('卡奇花椒锅巴','weibo'),('都市牧场特浓奶片','weibo'),
  ('FINUTE蒜味虾片','weibo'),('Lotus焦糖饼干','weibo'),('葡萄奶酥','fresh'),
 ]),
 ('烘焙熟食', '短保', [
  ('大月饼·芋泥麻薯','maigoo'),('大月饼·红豆蛋黄','maigoo'),('南瓜吐司','fresh'),
  ('绿豆糕·蔓越莓','fresh'),('绿豆糕·牛油果','fresh'),('红糖核桃面包','fresh'),
  ('潘娜托尼蛋糕','fresh'),('金枪鱼三明治','fresh'),('红丝绒蛋糕','cake'),('马斯卡彭蛋糕','cake'),
  ('DL香辣牛肉条','yicai'),('豆瓣麻辣手撕牛肉干','fresh'),('豆瓣甜肠','fresh'),
  ('韩式炸鸡','fresh'),('炸鸡腿','fresh'),
  ('卷凉皮','fresh'),('辣条烤肠','fresh'),('香辣面','fresh'),('馒头','report'),('红豆糕','report'),
 ]),
 ('饮品茶饮', '常温', [
  ('DL芒果复合果汁','limits'),('DL葡萄复合果汁','limits'),('DL桃复合果汁','limits'),
  ('DL番茄汁','limits'),('DL橙汁','smzdm'),('DL饮用天然矿泉水','yicai'),
  ('纯秋梨膏','fresh'),('儿童秋梨膏','fresh'),('枇杷秋梨膏','fresh'),
  ('DL精酿小麦啤酒','limits'),('DL精酿黑啤','limits'),('自由爱白酒','food'),
  ('UCC速溶咖啡','weibo'),('龙王有机纯豆浆粉','weibo'),('西湖藕粉','weibo'),
  ('茉莉飘雪','maigoo'),('布朗熟沱','maigoo'),('罐装小青柑','maigoo'),('小种红茶','tea'),
 ]),
 ('粮油调味', '常温', [
  ('DL压榨一级花生油','limits'),('DL黑豆生抽','limits'),('DL芝麻酱','limits'),
  ('DL小磨芝麻香油','limits'),('DL老抽','weibo'),('DL低芥酸菜籽油','douyin_oil'),
  ('DL葵花籽油','cake'),('德庄招牌牛肉酱','weibo'),('禾然乐童有机番茄沙司','weibo'),
  ('沁州黄小米','weibo'),('格琳诺尔有机亚麻籽油','weibo'),('晟麦牛油果油喷雾','weibo'),
  ('麦子妈妈肉酱意面','weibo'),('DL燕麦片','douyin_oat'),
 ]),
 ('清洁家居', '日用', [
  ('DL洗衣液','limits'),('DL香氛洁净洗衣凝珠','limits'),('DL果蔬餐具净','douyin_clean'),
  ('DL多功能洁面巾','limits'),('内衣洗衣液','maigoo'),('衣物除菌液','maigoo'),
  ('DL洁厕剂','weibo'),('DL卫生湿巾','weibo'),('皇宇校服净','weibo'),('皇宇去油王','weibo'),
  ('皇宇爆炸盐','weibo'),('清洁布','douyin_cloth'),('DL毛巾','yicai'),('DL垃圾袋','yicai'),
  ('DL筷子','yicai'),('DL钢丝球','yicai'),('棉拖鞋','report'),
 ]),
 ('个护美妆', '日用', [
  ('Sudee绷带面膜','weibo'),('EMWM黄芪参茸霜','weibo'),('黄芪精华水','weibo'),
  ('马油舒缓保湿霜','weibo'),('高资氨基酸洁面','weibo'),('LiLiA盈润保湿眼霜','weibo'),
  ('章华鱼子酱发膜','weibo'),('大王卫生巾','limits'),('奈丝公主卫生巾','limits'),
 ]),
 ('生鲜冷藏', '冷链', [
  ('形动力酸奶杯·奥奥巧克力碎味','fresh'),('活润酸奶','fresh'),
  ('自有品牌速冻水饺','fresh'),('鲜开始玉米','limits'),('豆腐','limits'),
 ]),
]
PRODUCTS = []
for category, storage, entries in GROUPS:
    for name, source in entries:
        PRODUCTS.append({
            'id': f'pdl-{len(PRODUCTS) + 1:03}', 'name': name, 'category': category,
            'storage': storage, 'source_ids': [source],
            'evidence': '报道提及' if source in {'limits', 'yicai', 'report', 'food', 'cake'} else '社区推荐',
            'spec': '规格、口味及在售情况待确认', 'price': None,
            'adult_only': name in {'DL精酿小麦啤酒', 'DL精酿黑啤', '自由爱白酒'},
        })
assert len(PRODUCTS) == 100
BY_ID = {item['id']: item for item in PRODUCTS}


def catalog():
    return {'products': PRODUCTS, 'sources': SOURCES, 'researched_at': '2026-10-07',
            'notice': '100项代购候选清单，综合公开报道与社区推荐，不是销量前100名。部分资料为历史记录；小红书笔记正文未能公开核验。商品规格、价格、库存与配送条件需逐项确认。'}
