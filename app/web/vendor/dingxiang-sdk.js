/**
 * vivo captcha js sdk 2.0.0
 */
(function () {
    if (!console || !console.log) {
        window.console.log = function () {
        }
        window.console.error = function () {
        }
    }

    //兼容IE,如果不存在Object.assign方法,则添加Object.assign方法
    if (typeof Object.assign != 'function') {
        Object.assign = function(target) {
            'use strict';
            if (target == null) {
                throw new TypeError('Cannot convert undefined or null to object');
            }

            target = Object(target);
            for (var index = 1; index < arguments.length; index++) {
                var source = arguments[index];
                if (source != null) {
                    for (var key in source) {
                        if (Object.prototype.hasOwnProperty.call(source, key)) {
                            target[key] = source[key];
                        }
                    }
                }
            }
            return target;
        };
    }

    var doc = window.document;
    var head = document.getElementsByTagName('head')[0];

    //script 加载器
    var scriptLoader = (function () {
        return {
            /**
             * 加载方法
             * @param url
             * @param onloadFn
             * @param onerrFn
             * @returns {HTMLScriptElement}
             */
            load: function (url, onloadFn, onerrFn) {
                var script = doc.createElement('script');
                script.type = 'text/javascript';
                script.id = "dx-captcha-script";
                script.src = url + "?_t=" + new Date().getTime();
                script.onload = function () {
                    if (typeof onloadFn == 'function') {
                        onloadFn();
                    }
                }
                script.onerror = function (e) {
                    if (typeof onerrFn == 'function') {
                        console.error('sdk js 加载失败!', e);
                        onerrFn(e);
                    }
                };
                head.appendChild(script);
                return script;
            }
        }
    })();

    /**
     * 内部状态
     * @type {Object}
     * @private
     */
    var _innerState = new Object();
    /*
     * sdk 加载状态
     * -1 - 加载失败
     *  0 - 尚未开始加载
     *  1 - 加载中
     *  2 - 加载成功
     */
    _innerState.sdkLoadState = 0;
    _innerState.err = null;
    /**
     * Vivo验证码类
     * @param params - 后台接口返回的对象
     * @param options
     * @private
     */
    var _VivoCaptcha = function (params, options) {
        var _captchaMe = this, _state = {hided: false}, _providerCaptcha = null, _params = params, _options = {
            element: '',
            //语言环境，取值：cn(默认),en
            language: 'cn',
            //取值： embed（默认）、inline、popup、oneclick
            style: 'embed',
            //浮动层位置，仅当 style 的值为 inline 时有效，可选项有 up（默认）、down 两种
            inlineFloatPosition: 'up',
            //浮动层位置，仅当 style 的值为 oneclick 时有效，可选项有 up
            oneClickFloatPosition: '',
            customStyle: null,
            customLanguage: null,
            width: 300,
            overlayClose: true,
            isDark: false,
            scale: 1.0,
            afterShow: function () {

            },

            before_verifySuccess: function () {

            },
            //校验成功,this 上下文将绑定为VivoCaptcha实例
            verifySuccess: function (token) {

            },
            after_verifySuccess: function () {

            },

            before_verifyFail: function () {

            },
            //校验失败，this 上下文将绑定为VivoCaptcha实例
            verifyFail: function (e) {

            },
            after_verifyFail: function () {

            },

            //关闭回调
            hide: function () {

            },
            //加载sdk js 成功
            loadSdkSuccess: function () {
            },
            //加载sdk js 失败
            loadSdkFail: function (e) {

            },
            //loadFail,加载失败时触发
            loadFail: function (e) {

            },

            before_ready: function () {

            },
            //验证码准备就绪
            ready: function () {

            },
            after_ready: function () {

            },

            before_dragStart: function () {

            },
            //背景图渲染
            bgRendered: function () {

            },
            after_bgRendered: function () {

            },

            before_bgRendered: function () {

            },
            //背景图渲染
            render: function () {

            },
            after_render: function () {

            },

            before_render: function () {

            },
            //用户开始拖动滑块
            dragStart: function () {

            },
            after_dragStart: function () {

            },

            before_dragEnd: function () {

            },
            //用户释放滑块，结束拖动
            dragEnd: function () {

            },
            after_dragEnd: function () {

            },

            before_verify: function () {

            },
            //向校验接口提交数据进行校验
            verify: function () {

            },
            after_verify: function () {

            },

            before_verifyDone: function () {

            },
            //校验接口已返回数据
            verifyDone: function () {

            },
            after_verifyDone: function () {

            },

            //加载sdk js 失败提示，将在调用show方法时多次调用
            loadSdkFailTipOnShow: function (e) {

            }
        };

        Object.assign(_options, options);

        _options.appId = params.appId;
        _options.jsSdkUrl = params.jsSdkUrl;
        _options.bakJsSdkUrl = params.bakJsSdkUrl;
        // _options.apiServer = params.apiServer;
        // _options.constIDServer = params.constIDServer;
        // _options.constID_js = params.constID_js;
        // _options.ua_js = params.ua_js;
        // _options.noLogo = params.noLogo;
        // _options.isSaas = params.isSaas;

        //sdk 加载成功函数
        var _loadSdkSuccess = function () {
            if (typeof _options.loadSdkSuccess == 'function') {
                _options.loadSdkSuccess();
            }
            _innerState.sdkLoadState = 2;
        }
        //sdk 加载失败函数
        var _loadSdkFail = function (e) {
            if (typeof _options.loadSdkFail == 'function') {
                _options.loadSdkFail(e);
            }
            _innerState.sdkLoadState = -1;
            _innerState.err = e;
        }
        //sdk 加载失败后，在调用show时的提示，将在show调用时调用
        var _loadSdkFailTipOnShow = function () {
            if (typeof _options.loadSdkFailTipOnShow == 'function') {
                _options.loadSdkFailTipOnShow(_innerState.err);
            }
        }

        //sdk 加载中调用方法，将在sdk初始化中被调用：1. 初始化时；2. 调用show时若还在初始化中时
        var _onSdkLoading = function () {
            if (typeof _options.onSdkLoading == 'function') {
                _options.onSdkLoading();
            }
        }

        //展示验证码
        var _show = function () {
            //加载失败
            if (_innerState.sdkLoadState < 0) {
                _loadSdkFailTipOnShow()
                return;
            }
            if (_innerState.sdkLoadState == 1) {
                //若没有加载成功，则等待一会再重新展示
                setTimeout(_show, 50);
                return;
            }
            //寻找验证码展示组件
            var element = _options.element;
            if (typeof _options.element == 'string') {
                element = doc.getElementById(_options.element);
            }
            _captchaMe.element = element;
            element.style.display = "block";
            element.innerHTML = '验证码加载中(10%)...';
            //英语环境宽度最少300
            if (_options.language == 'en') {
                _options.width = _options.width < 300 ? 300 : _options.width;
            }
            if (_providerCaptcha == null) {
                var _opts = Object.assign(_params, {
                    appId: _options.appId,
                    success: function (token) {
                        _options.verifySuccess.call(_captchaMe, token);
                    },
                    language: _options.language,
                    fail: function (e) {
                        _options.verifyFail.call(_captchaMe, e);
                    },
                    width: _options.width,
                    style: _options.style,
                    inlineFloatPosition: _options.inlineFloatPosition,
                    oneClickFloatPosition: _options.oneClickFloatPosition,
                    customStyle: _options.customStyle,
                    customLanguage: _options.customLanguage,
                    overlayClose: _options.overlayClose,
                    scale: _options.scale,
                    isDark: _options.isDark
                });
                _providerCaptcha = _dx.Captcha(element, _opts)
                _providerCaptcha.on('hide', function (e) {
                    _state.hided = true;
                    _options.hide.call(_captchaMe,e);
                })

                _providerCaptcha.on('loadFail', function (e) {
                    _options.loadFail.call(_captchaMe,e);
                })

                _providerCaptcha.on('before_ready', function () {
                    _options.before_ready.call(_captchaMe);
                })
                _providerCaptcha.on('ready', function () {
                    _options.ready.call(_captchaMe);
                })
                _providerCaptcha.on('after_ready', function () {
                    _options.after_ready.call(_captchaMe);
                })

                _providerCaptcha.on('before_dragStart', function () {
                    _options.before_dragStart.call(_captchaMe);
                })
                _providerCaptcha.on('dragStart', function () {
                    _options.dragStart.call(_captchaMe);
                })
                _providerCaptcha.on('after_dragStart', function () {
                    _options.after_dragStart.call(_captchaMe);
                })


                _providerCaptcha.on('before_dragEnd', function () {
                    _options.before_dragEnd.call(_captchaMe);
                })
                _providerCaptcha.on('dragEnd', function () {
                    _options.dragEnd.call(_captchaMe);
                })
                _providerCaptcha.on('after_dragEnd', function () {
                    _options.after_dragEnd.call(_captchaMe);
                })

                _providerCaptcha.on('before_verify', function () {
                    _options.before_verify.call(_captchaMe);
                })
                _providerCaptcha.on('verify', function () {
                    _options.verify.call(_captchaMe);
                })
                _providerCaptcha.on('after_verify', function () {
                    _options.after_verify.call(_captchaMe);
                })

                _providerCaptcha.on('before_render', function () {
                    _options.before_render.call(_captchaMe);
                })
                _providerCaptcha.on('render', function () {
                    _options.render.call(_captchaMe);
                })
                _providerCaptcha.on('after_render', function () {
                    _options.after_render.call(_captchaMe);
                })

                _providerCaptcha.on('before_bgRendered', function () {
                    _options.before_bgRendered.call(_captchaMe);
                })
                _providerCaptcha.on('bgRendered', function () {
                    _options.bgRendered.call(_captchaMe);
                })
                _providerCaptcha.on('after_bgRendered', function () {
                    _options.after_bgRendered.call(_captchaMe);
                })

                _providerCaptcha.on('before_verifyDone', function () {
                    _options.before_verifyDone.call(_captchaMe);
                })
                _providerCaptcha.on('verifyDone', function () {
                    _options.verifyDone.call(_captchaMe);
                })
                _providerCaptcha.on('after_verifyDone', function () {
                    _options.after_verifyDone.call(_captchaMe);
                })

                _providerCaptcha.on('before_verifyFail', function () {
                    _options.before_verifyFail.call(_captchaMe);
                })
                _providerCaptcha.on('after_verifyFail', function () {
                    _options.after_verifyFail.call(_captchaMe);
                })

                _providerCaptcha.on('before_verifySuccess', function () {
                    _options.before_verifySuccess.call(_captchaMe);
                })
                _providerCaptcha.on('after_verifySuccess', function () {
                    _options.after_verifySuccess.call(_captchaMe);
                })




            }
            if (_state.hided) {
                _providerCaptcha.reload();
            }
            _providerCaptcha.show();
            _state.hided = false;
            if (typeof _options.afterShow == 'function') {
                _options.afterShow.call(_captchaMe);
            }
        }

        /**
         * 初始化
         * @private
         */
        this._init = function () {
            //只有sdk未初始化才初始sdk
            if (_innerState.sdkLoadState == 0) {
                //加载中
                _innerState.sdkLoadState = 1;
                _onSdkLoading();
                scriptLoader.load(_options.jsSdkUrl, function () {
                    //加载完成...
                    _loadSdkSuccess();
                }, function (e) {
                    //加载失败...
                    _loadSdkFail(e);
                });
            }
        }

        //展示验证码
        this.show = function () {
            //调用展示逻辑
            _show();
        }

        //隐藏验证码
        this.hide = function () {
            if (_providerCaptcha) {
                _providerCaptcha.hide();
                _state.hided = true;
            }
        }

        //重新加载验证码
        this.reload = function () {
            if (_providerCaptcha) {
                _providerCaptcha.reload();
            }
        }

        //设备唯一标识
        this.constId = function(){
            return 'CID:'+new Date().getTime();
        }
        //初始化
        this._init();
    };
    window.VivoCaptcha = _VivoCaptcha;
})();